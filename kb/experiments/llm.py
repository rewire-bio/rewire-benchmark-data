"""One way to call a model from an arm: pinned id, JSON schema output, answer cache, spend cap.

Every call is keyed by the sha256 of everything that shapes the answer (model id, effort, system
text, content blocks, schema) plus the repeat number. A key that is in the cache is answered from
it and costs nothing, so a rerun of an unchanged arm reproduces its entry exactly. A key that is not
in the cache is a paid call, and is refused once the run's recorded spend plus the worst case for
this call would pass the cap.

A cut-off answer is recorded as a failed call. A refusal is counted on its own and never cached, so
a later run asks again; with `fallback` set, a refused call is asked once more of that model, and
the stored answer names the model that gave it.

The Anthropic client is created only when a paid call is made, from the environment
(ANTHROPIC_API_KEY in the workflow). Tests pass their own client.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
from pathlib import Path

# US dollars per million tokens (input, output), Anthropic API list prices read 16 Dec 2026.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
}
# Asked when the pinned model refuses a call, in runs that build the knowledge base. Experiments
# that compare models leave it off.
FALLBACK = "claude-sonnet-5-5"
# Haiku 5.5 costs five times as much per token on prompts over 100,000 tokens.
HAIKU_LONG_PROMPT = (100_000, 5.0)


class BudgetExceeded(RuntimeError):
    pass


# Page images rendered on different machines differ in their bytes (fonts, PNG encoder), so an
# image registered here is keyed by what it shows: its file's sha256, page number and resolution.
IMAGE_IDS: dict[str, str] = {}


# A text block that names a file is keyed with the file's sha256 in place of the name, so the same
# paper laid out under other file names replays the same answers. Registered as text -> keyed text.
TEXT_IDS: dict[str, str] = {}
# The same text as it read under file names used before, so answers cached then are still found.
TEXT_BEFORE: dict[str, list[str]] = {}


def named_text(text: str, keyed: str, before: list[str] | None = None) -> dict:
    """A text block whose cache key uses `keyed` (the same text with file names replaced by hashes).
    `before` lists the text under earlier names of the same file."""
    TEXT_IDS[text] = keyed
    TEXT_BEFORE[text] = [b for b in before or [] if b != text]
    return {"type": "text", "text": text}


def earlier_keys(model: str, effort: str, system: str, content: list[dict], schema: dict, repeat: int) -> list[str]:
    """Keys the same call had before file names were replaced by hashes: under its current names,
    then with each named block under its earlier names."""
    keys = [call_key(model, effort, system, content, schema, repeat, names=False)]
    for i, b in enumerate(content):
        for text in TEXT_BEFORE.get(b.get("text"), []) if b.get("type") == "text" else []:
            swapped = [*content[:i], {"type": "text", "text": text}, *content[i + 1:]]
            keys.append(call_key(model, effort, system, swapped, schema, repeat, names=False))
    return keys


def keyed_content(content: list[dict], names: bool = True) -> list[dict]:
    out = []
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

    def _client(self):
        if self.client is None:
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
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False))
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
        self.spent += cost
        self.answers_cost += cost
        data = None
        if message.stop_reason == "end_turn":
            text = next((b.text for b in message.content if b.type == "text"), None)
            data = json.loads(text) if text else None
        return {"data": data, "stop_reason": message.stop_reason, "model": message.model, "usage": usage, "cost_usd": cost}
