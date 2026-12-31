"""One way to call a model from an arm: pinned id, JSON schema output, answer cache, spend cap.

Every call is keyed by the sha256 of everything that shapes the answer (model id, effort, system
text, content blocks, schema) plus the repeat number. A key that is in the cache is answered from
it and costs nothing, so a rerun of an unchanged arm reproduces its entry exactly. A key that is not
in the cache is a paid call, and is refused once the run's recorded spend plus the worst case for
this call would pass the cap.

A cut-off answer is recorded as a failed call. A refusal is counted on its own and never cached, so
a later run asks again; with `fallback` set, a refused call is asked once more of that model, and
the stored answer names the model that gave it.

The client is created only when a paid call is made, from the environment: the Anthropic API
(ANTHROPIC_API_KEY), or the same Claude models through OpenRouter when LLM_PROVIDER=openrouter
(OPENROUTER_API_KEY). The model id and the cache key stay the same either way, so answers stored
from one are read by the other. Tests pass their own client.

With LLM_PROVIDER=local a question with no stored answer goes to a model on this machine instead
(Ollama at LOCAL_MODEL_URL, the model named by LOCAL_MODEL). It costs nothing and is stored under
a key of its own that names the local model, so a local answer is never read as the pinned model's;
an answer the pinned model already gave is still used first.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

# US dollars per million tokens (input, output), Anthropic API list prices read 16 Dec 2026.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
    # Not Claude: asked through OpenRouter only, under its own id (price read there 22 Dec 2026).
    "deepseek/deepseek-v4.1-flash": (0.13, 0.59),
}
# Asked when the pinned model refuses a call, in runs that build the knowledge base. Experiments
# that compare models leave it off.
FALLBACK = "claude-sonnet-5-5"
# Haiku 5.5 costs five times as much per token on prompts over 100,000 tokens.
HAIKU_LONG_PROMPT = (100_000, 5.0)


def cache_fallback_models() -> tuple[str, ...]:
    """Earlier models whose cached answer may be reused before making a paid call."""
    raw = os.environ.get("PIPELINE_CACHE_FALLBACK_MODELS") or ""
    return tuple(m.strip() for m in raw.split(",") if m.strip())


def keep(path: Path, record: dict) -> None:
    """Store an answer whole: written beside its place and moved there in one step, so two papers
    that get the same answer at once cannot leave a file that is part one and part the other."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
    part.write_text(json.dumps(record, ensure_ascii=False))
    os.replace(part, path)


class BudgetExceeded(RuntimeError):
    pass


_TAG_LOCK = threading.RLock()
_TAG_LIMIT = 4096
# Page images rendered on different machines differ in their bytes (fonts, PNG encoder), so an
# image registered here is keyed by what it shows: its file's sha256, page number and resolution.
IMAGE_IDS: dict[str, str] = {}


# A text block that names a file is keyed with the file's sha256 in place of the name, so the same
# paper laid out under other file names replays the same answers. Registered as text -> keyed text.
TEXT_IDS: dict[str, str] = {}
# The same text as it read under file names used before, so answers cached then are still found.
TEXT_BEFORE: dict[str, list[str]] = {}


def _remember(mapping: dict, key: str, value) -> None:
    """Store a cache-key mapping under lock, bounding memory on long multi-paper runs."""
    with _TAG_LOCK:
        mapping[key] = value
        while len(mapping) > _TAG_LIMIT:
            mapping.pop(next(iter(mapping)))


def named_text(text: str, keyed: str, before: list[str] | None = None) -> dict:
    """A text block whose cache key uses `keyed` (the same text with file names replaced by hashes).
    `before` lists the text under earlier names of the same file."""
    _remember(TEXT_IDS, text, keyed)
    _remember(TEXT_BEFORE, text, [b for b in before or [] if b != text])
    return {"type": "text", "text": text}


def earlier_keys(model: str, effort: str, system: str, content: list[dict], schema: dict, repeat: int) -> list[str]:
    """Keys the same call had before file names were replaced by hashes: under its current names,
    then with each named block under its earlier names."""
    keys = [call_key(model, effort, system, content, schema, repeat, names=False)]
    for i, b in enumerate(content):
        with _TAG_LOCK:
            earlier = list(TEXT_BEFORE.get(b.get("text"), [])) if b.get("type") == "text" else []
        for text in earlier:
            swapped = [*content[:i], {"type": "text", "text": text}, *content[i + 1:]]
            keys.append(call_key(model, effort, system, swapped, schema, repeat, names=False))
    return keys


def keyed_content(content: list[dict], names: bool = True) -> list[dict]:
    out = []
    with _TAG_LOCK:
        for b in content:
            data = b.get("source", {}).get("data") if b.get("type") == "image" else None
            ident = IMAGE_IDS.get(hashlib.sha256(data.encode()).hexdigest()) if data else None
            if ident:
                out.append({"type": "image", "image_id": ident})
            elif names and b.get("type") == "text" and b["text"] in TEXT_IDS:
                out.append({"type": "text", "text": TEXT_IDS[b["text"]]})
            else:
                out.append(b)
    return out


def call_key(model: str, effort: str, system: str, content: list[dict], schema: dict, repeat: int,
             names: bool = True) -> str:
    """`names=False` gives the key used before file names were replaced by hashes."""
    body = json.dumps({"model": model, "effort": effort, "system": system, "content": keyed_content(content, names),
                       "schema": schema, "repeat": repeat}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES[model]
    if model == "claude-haiku-5-5" and input_tokens > HAIKU_LONG_PROMPT[0]:
        price_in, price_out = price_in * HAIKU_LONG_PROMPT[1], price_out * HAIKU_LONG_PROMPT[1]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


def image_tokens(block: dict) -> int:
    """Estimate for one PNG image block: its pixels / 750, read from the PNG header, at least 2,500."""
    head = base64.b64decode(block["source"]["data"][:44])
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    return max(2500, width * height // 750)


def rough_tokens(content: list[dict], system: str) -> int:
    """Upper estimate of input tokens before the call: 1 token per 2.5 characters, plus the images."""
    chars = len(system) + sum(len(b.get("text", "")) for b in content)
    return int(chars / 2.5) + sum(image_tokens(b) for b in content if b.get("type") == "image")


class Session:
    """Cache and spend for one run. `spent` counts paid calls made through this session only."""

    def __init__(self, cache: Path, cap_usd: float, client=None, fallback: str | None = None):
        self.cache, self.cap_usd, self.client, self.fallback = cache, cap_usd, client, fallback
        self.spent = 0.0  # paid in this run
        self.answers_cost = 0.0  # what every answer used cost when it was first paid for
        self.calls = {"cached": 0, "paid": 0, "failed": 0, "refused": 0, "fallback": 0}
        if local_model() or subscription_model():
            # counted from the start, so a caller that compares the counters before and after a piece
            # of work (the extractor) finds the key on both sides
            self.calls["local"] = 0
        self.local = None  # tests put their own local model here
        self.subscription = None  # and their own Claude Code sign-in here
        self._lock = threading.RLock()

    def _client(self):
        if self.client is None:
            if os.environ.get("LLM_PROVIDER") == "openrouter":
                self.client = OpenRouter(os.environ["OPENROUTER_API_KEY"])
            else:
                import anthropic
                self.client = anthropic.Anthropic()
        return self.client

    def ask(self, model: str, system: str, content: list[dict], schema: dict, repeat: int,
            effort: str = "high", max_tokens: int = 64000) -> dict:
        """Returns {"data": parsed JSON or None, "stop_reason", "usage", "cost_usd", "cached"}."""
        if model not in PRICES:
            raise ValueError(f"model {model} has no pinned price; add it to PRICES")
        key = call_key(model, effort, system, content, schema, repeat)
        path = self.cache / "llm" / f"{key}.json"
        if not path.exists():
            # An answer stored under the file-name key is the same answer: keep it under the new key.
            for earlier in earlier_keys(model, effort, system, content, schema, repeat):
                legacy = self.cache / "llm" / f"{earlier}.json"
                if legacy != path and legacy.exists():
                    shutil.copyfile(legacy, path)
                    break
        if not path.exists():
            for fb in cache_fallback_models():
                fb_path = self.cache / "llm" / f"{call_key(fb, effort, system, content, schema, repeat)}.json"
                if fb_path.exists():
                    stored_fb = json.loads(fb_path.read_text())
                    if stored_fb.get("stop_reason") != "refusal":
                        self.calls["cached"] += 1
                        self.answers_cost += stored_fb["cost_usd"]
                        return {**stored_fb, "cached": True}
        stored = json.loads(path.read_text()) if path.exists() else None
        if stored and stored["stop_reason"] == "refusal":
            # A refusal stored by an earlier version is asked again when the cap allows it.
            if self.spent + self._worst(model, system, content, max_tokens) > self.cap_usd:
                self.calls["refused"] += 1
                return {**stored, "cached": True}
            stored = None
        if stored:
            self.calls["cached"] += 1
            self.answers_cost += stored["cost_usd"]
            return {**stored, "cached": True}
        if local_model():
            return self._local(local_model(), effort, system, content, schema, repeat, max_tokens)
        if subscription_model():
            return self._local(subscription_model(), effort, system, content, schema, repeat, max_tokens,
                               SUBSCRIPTION_PREFIX, self.subscription or subscription_chat)
        record = self._paid(model, system, content, schema, effort, max_tokens)
        if record["stop_reason"] == "refusal":
            self.calls["refused"] += 1
            if not self.fallback or self.fallback == model:
                return {**record, "cached": False}
            again = self._paid(self.fallback, system, content, schema, effort, max_tokens)
            again["cost_usd"] += record["cost_usd"]
            again["refused_by"] = model
            record = again
            if record["stop_reason"] == "refusal":
                return {**record, "cached": False}
            self.calls["fallback"] += 1
        self.calls["paid" if record["data"] is not None else "failed"] += 1
        keep(path, record)
        return {**record, "cached": False}

    def _local(self, name: str, effort: str, system: str, content: list[dict], schema: dict, repeat: int,
               max_tokens: int, prefix: str | None = None, chat=None) -> dict:
        """The answer of a model that is not paid by the call (the local model, or Claude through this
        machine's sign-in): stored under its own key, free, and kept only when it is whole."""
        prefix = prefix or LOCAL_PREFIX
        path = self.cache / "llm" / f"{call_key(prefix + name, effort, system, content, schema, repeat)}.json"
        if path.exists():
            self.calls["cached"] += 1
            return {**json.loads(path.read_text()), "cached": True}
        ask = chat or self.local or local_chat
        record = ask(name, system, content, schema, min(max_tokens, LOCAL_MAX_TOKENS))
        if record["stop_reason"] == "malformed":
            # an answer that is no JSON is asked for once more: read as no answer, a stage takes it
            # for "nothing found" (the systems judge: no label is a system)
            record = ask(name, system, content, schema, min(max_tokens, LOCAL_MAX_TOKENS))
        self.calls["paid" if record["data"] is not None else "failed"] += 1
        self.calls["local"] = self.calls.get("local", 0) + 1
        if record["data"] is not None:
            keep(path, record)
        return {**record, "cached": False}

    def _worst(self, model: str, system: str, content: list[dict], max_tokens: int) -> float:
        return cost_usd(model, rough_tokens(content, system), max_tokens)

    def _paid(self, model: str, system: str, content: list[dict], schema: dict, effort: str, max_tokens: int) -> dict:
        if model not in PRICES:
            raise ValueError(f"model {model} has no pinned price; add it to PRICES")
        worst = self._worst(model, system, content, max_tokens)
        if self.spent + worst > self.cap_usd:
            raise BudgetExceeded(f"spent ${self.spent:.2f}; this call could cost ${worst:.2f}; cap ${self.cap_usd:.2f}")
        with self._client().messages.stream(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        ) as stream:
            message = stream.get_final_message()
        usage = {"input_tokens": message.usage.input_tokens, "output_tokens": message.usage.output_tokens}
        cost = cost_usd(model, usage["input_tokens"], usage["output_tokens"])
        with self._lock:
            self.spent += cost
            self.answers_cost += cost
        data = None
        if message.stop_reason == "end_turn":
            text = next((b.text for b in message.content if b.type == "text"), None)
            data = json.loads(text) if text else None
        return {"data": data, "stop_reason": message.stop_reason, "model": message.model, "usage": usage, "cost_usd": cost}


LOCAL_PREFIX = "local:"
LOCAL_URL = "http://localhost:11434"
LOCAL_DEFAULT = "qwen3.5:9b"
LOCAL_MAX_TOKENS = 8000  # a local model's context is small; a longer answer is cut and asked in halves
LOCAL_STOPS = {"stop": "end_turn", "length": "max_tokens"}


def local_model() -> str | None:
    """The local model new questions go to, when LLM_PROVIDER=local."""
    return os.environ.get("LOCAL_MODEL", LOCAL_DEFAULT) if os.environ.get("LLM_PROVIDER") == "local" else None


SUBSCRIPTION_PREFIX = "subscription:"
SUBSCRIPTION_DEFAULT = "claude-sonnet-5-5"
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def subscription_model() -> str | None:
    """The Claude model new questions go to through Claude Code's sign-in on this machine, when
    LLM_PROVIDER=subscription. For runs on a person's own machine: it draws on their plan."""
    if os.environ.get("LLM_PROVIDER") != "subscription":
        return None
    return os.environ.get("SUBSCRIPTION_MODEL", SUBSCRIPTION_DEFAULT)


def subscription_prompt(content: list[dict], schema: dict) -> str:
    """The question's text as one text, with the schema the answer must follow."""
    text = "\n\n".join(b.get("text", "") for b in content if b.get("type") != "image")
    return (f"{text}\n\nAnswer with one JSON object that follows this JSON schema, and nothing else:\n"
            f"{json.dumps(schema, ensure_ascii=False)}")


def subscription_message(content: list[dict], schema: dict) -> dict | None:
    """The question as one user message for a question with images (a page of a PDF, a figure): the
    images as they were given, then the text. None for a question of text alone, which is sent as text."""
    images = [b for b in content if b.get("type") == "image"]
    if not images:
        return None
    blocks = [*images, {"type": "text", "text": subscription_prompt(content, schema)}]
    return {"type": "user", "message": {"role": "user", "content": blocks}, "parent_tool_use_id": None}


def braced(text: str) -> dict | None:
    """The JSON object inside a reply that wraps it in words, from its first brace to its last."""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def subscription_record(name: str, text: str | None, stop: str = "end_turn") -> dict:
    data = None
    if text and stop == "end_turn":
        try:
            data = json.loads(FENCE.sub("", text.strip()))
        except ValueError:
            data = braced(text)  # the object with a sentence before or after it
            stop = stop if data is not None else "malformed"
    elif stop == "end_turn":
        stop = "empty"
    return {"data": data if isinstance(data, dict) else None, "stop_reason": stop,
            "model": SUBSCRIPTION_PREFIX + name, "usage": {}, "cost_usd": 0.0}


def subscription_chat(name: str, system: str, content: list[dict], schema: dict, max_tokens: int) -> dict:  # pragma: no cover - Claude Code
    """One answer from Claude Code with no tools, signed in as this machine is (no key in its environment)."""
    import asyncio

    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    message = subscription_message(content, schema)

    async def one():
        yield message

    prompt = one() if message else subscription_prompt(content, schema)
    options = ClaudeAgentOptions(system_prompt=system, tools=[], setting_sources=[], max_turns=1, model=name,
                                 env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": "",
                                      "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1"})

    async def ask() -> tuple[str | None, str]:
        got: tuple[str | None, str] = (None, "no result")
        async for message in query(prompt=prompt, options=options):  # read to its end: the SDK closes it then
            if isinstance(message, ResultMessage):
                got = message.result, "end_turn" if not message.is_error else str(message.subtype)
        return got

    return subscription_record(name, *asyncio.run(ask()))


def local_body(name: str, system: str, content: list[dict], schema: dict, max_tokens: int) -> dict:
    """An Ollama chat request: the schema as the answer's format, images beside the text, no thinking text."""
    text = "\n\n".join(b.get("text", "") for b in content if b.get("type") != "image")
    images = [b["source"]["data"] for b in content if b.get("type") == "image"]
    user = {"role": "user", "content": text, **({"images": images} if images else {})}
    return {"model": name, "stream": False, "think": False, "format": schema,
            "messages": [{"role": "system", "content": system}, user],
            "options": {"temperature": 0, "num_predict": max_tokens}}


def local_record(name: str, reply: dict) -> dict:
    stop = LOCAL_STOPS.get(reply.get("done_reason"), reply.get("done_reason"))
    text = (reply.get("message") or {}).get("content") or ""
    data = None
    if stop == "end_turn" and text:
        try:
            data = json.loads(text)
        except ValueError:
            stop = "malformed"
    usage = {"input_tokens": reply.get("prompt_eval_count", 0), "output_tokens": reply.get("eval_count", 0)}
    return {"data": data, "stop_reason": stop, "model": LOCAL_PREFIX + name, "usage": usage, "cost_usd": 0.0}


def local_chat(name: str, system: str, content: list[dict], schema: dict, max_tokens: int) -> dict:  # pragma: no cover - network
    body = json.dumps(local_body(name, system, content, schema, max_tokens)).encode()
    req = urllib.request.Request(os.environ.get("LOCAL_MODEL_URL", LOCAL_URL).rstrip("/") + "/api/chat", data=body,
                                 method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return local_record(name, json.loads(r.read()))


POST_TRIES = 3
OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
STOPS = {"stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}


def openrouter_model(model: str) -> str:
    """OpenRouter's id of a pinned model: claude-haiku-5-5 is anthropic/claude-haiku-5.5; a model
    pinned under OpenRouter's own id ("deepseek/...") keeps it."""
    if "/" in model:
        return model
    name, major, minor = model.rsplit("-", 2)
    return f"anthropic/{name}-{major}.{minor}"


def openrouter_content(block: dict) -> dict:
    """An Anthropic content block as an OpenAI-style one: text as it is, a base64 image as a data URL."""
    if block.get("type") == "image":
        src = block["source"]
        return {"type": "image_url", "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}}
    return {"type": "text", "text": block.get("text", "")}


class OpenRouter:
    """Stands in for anthropic.Anthropic() with the one call a Session makes, messages.stream(),
    sent to OpenRouter's chat completions with the schema as a strict JSON response format, and only
    to providers that honour it. `post(body)` returns the parsed response (tests pass their own)."""

    def __init__(self, key: str, post=None):
        self.key, self.messages = key, self
        self.post = post or self._post

    def _post(self, body: dict) -> dict:  # pragma: no cover - network
        req = urllib.request.Request(
            OPENROUTER,
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "User-Agent": "rewire-benchmark-data/1.0",
            },
        )
        for attempt in range(POST_TRIES):  # a dropped connection mid-reply is asked again, not the end of the paper
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:400]
                raise urllib.error.HTTPError(e.url, e.code, f"{e.msg}: {detail}", e.hdrs, None) from e
            except (http.client.HTTPException, ConnectionError, TimeoutError, urllib.error.URLError):
                if attempt == POST_TRIES - 1:
                    raise
                time.sleep(2 * (attempt + 1))

    def stream(self, model: str, max_tokens: int, system: str, messages: list[dict], output_config: dict):
        body = {
            "model": openrouter_model(model), "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system},
                         *({"role": m["role"], "content": [openrouter_content(b) for b in m["content"]]} for m in messages)],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True, "schema": output_config["format"]["schema"]}},
            "reasoning": {"effort": output_config.get("effort", "high")},
            "provider": {"require_parameters": True},
        }
        reply = self.post(body)
        if "error" in reply:
            raise RuntimeError(f"OpenRouter: {reply['error']}")
        choice = reply["choices"][0]
        text = choice["message"].get("content") or ""
        usage = reply.get("usage") or {}
        message = SimpleNamespace(
            stop_reason=STOPS.get(choice.get("finish_reason"), choice.get("finish_reason")),
            model=reply.get("model", body["model"]),
            content=[SimpleNamespace(type="text", text=text)] if text else [],
            usage=SimpleNamespace(input_tokens=usage.get("prompt_tokens", 0), output_tokens=usage.get("completion_tokens", 0)))

        class Ctx:
            def __enter__(self):
                return SimpleNamespace(get_final_message=lambda: message)

            def __exit__(self, *a):
                return False
        return Ctx()
