"""Run one agent task in the Claude Agent SDK, with a spend cap and an answer cache.

A task is a system prompt, a user prompt and in-process tools. The agent's only way to answer is a
tool of the task (for example `submit`), so the same code works for any model that can call tools.
The SDK's built-in tools (files, shell, web) are switched off.

Providers:

- `anthropic`: Claude through the Anthropic API (ANTHROPIC_API_KEY). Cost is the SDK's own figure.
- `subscription`: Claude through the Claude Code sign-in of this machine (`claude` logged in to a
  Claude plan, or CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`). It draws on the plan's usage
  limits and is charged nothing here. For runs on a person's own machine.
- `openrouter`: any model OpenRouter serves (OPENROUTER_API_KEY), through its Anthropic-format
  endpoint, for example DeepSeek. Cost is counted from the token usage at the prices in PRICES,
  with cached input counted at the full input price, so it is an upper figure.

Every finished task is stored under `<cache>/llm/agent-<key>.json`, keyed by the sha256 of what
shapes the answer (provider, model, effort, turn limit, system, prompt, `extra`). A stored task is
replayed for nothing, so a rerun of an unchanged eval costs nothing. A task is refused when the
run's spend plus its worst case would pass the cap.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# US dollars per million tokens (input, output). OpenRouter list prices read 19 Dec 2026
# (openrouter.ai/api/v1/models); Anthropic list prices as in kb/experiments/llm.py.
PRICES: dict[str, tuple[float, float]] = {
    "deepseek/deepseek-v4-pro": (0.881228, 1.5082),
    "deepseek/deepseek-v4-flash": (0.09, 0.18),
    "deepseek/deepseek-v3.2": (0.26, 0.38),
    "deepseek/deepseek-v4.1-flash": (0.13, 0.59),
    "anthropic/claude-sonnet-5.5": (2.00, 10.00),  # through OpenRouter (22 Dec prices)
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
PROVIDERS = ("anthropic", "openrouter", "local", "subscription")
FREE = ("local", "subscription")  # no charge by the call: no cap applies and nothing is drawn from a budget
OPENROUTER = "https://openrouter.ai/api"
# A model served on this machine with the Anthropic Messages API (Ollama, llama.cpp server). Free.
LOCAL = "http://localhost:11434"
SERVER = "task"
TURN_TOKENS = (1_500, 1_500)  # worst case per turn: tool output read, tokens written


OUT_OF_TURNS = "error_max_turns"  # the agent's stop reason when it has used max_turns
STARTS = 3  # times an agent run is started when the agent process does not answer in time


class BudgetExceeded(RuntimeError):
    pass


MIN_CONTEXT = 16_384  # tokens: the system prompt, tool list and one opened table need about this much


def local_context(model: str, base: str = LOCAL, http: Callable[[str, dict | None], dict] | None = None) -> int | None:
    """The context length an Ollama server is serving `model` with, after loading it; None if unknown.
    Ollama's default (4,096 tokens on some installs) silently cuts an agent's prompt."""
    http = http or _http_json
    try:
        http(f"{base}/api/generate", {"model": model, "prompt": "", "keep_alive": "15m"})
        loaded = http(f"{base}/api/ps", None)
    except Exception:
        return None
    for m in loaded.get("models") or []:
        if m.get("name") == model or m.get("model") == model:
            return m.get("context_length")
    return None


def _http_json(url: str, body: dict | None) -> dict:  # pragma: no cover - network
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read() or b"{}")


@dataclass
class Task:
    """One agent run. `tools` are SdkMcpTool objects; `answers` is filled by the task's own tools."""

    system: str
    prompt: str
    tools: list[Any]
    answers: list[Any] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)  # also shapes the answer, e.g. a hash of the paper text
    nudge: str = ""  # said once in the same session when the agent stops without answering (not keyed)
    side_cost: list[float] = field(default_factory=list)  # paid by the task's tools, e.g. an image model
    transcript: Any = None  # tools.Transcript: every tool call and its output, kept with the answer
    empty_ok: bool = False  # a run that ends normally without answers has answered (stored, not asked again)
    answer_tool: str = ""  # the only tool offered in the nudge pass, so the agent answers instead of reading on
    # Tools kept beside the answer tool in the nudge pass, which is short (6 turns): an answer that
    # must cite a place the agent opened ("record" refuses a locator never opened) needs the reading
    # tools, or the agent that found the place and did not open it can only answer nothing.
    nudge_tools: list[str] = field(default_factory=list)
    servers: dict[str, Any] = field(default_factory=dict)  # other MCP servers the agent may call, by name
    server_tools: list[str] = field(default_factory=list)  # their tools the agent is allowed, by full name


KG_ARCHIVE = re.compile(r"kg-(.+?)\.tar\.gz$")


def graph_version(bundle: str) -> str:
    """The release a knowledge graph bundle holds: its manifest's version, or the version in an
    archive's name. Part of the key of every answer an agent gave with the graph at hand."""
    manifest = Path(bundle) / "manifest.json"
    if manifest.is_file():
        return str(json.loads(manifest.read_text()).get("version") or Path(bundle).name)
    named = KG_ARCHIVE.search(Path(bundle).name)
    return named.group(1) if named else Path(bundle).name


def env_for(provider: str, model: str, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the SDK's Claude Code process."""
    environ = os.environ if environ is None else environ
    base = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1"}
    if provider == "anthropic":
        return {**base, "ANTHROPIC_API_KEY": environ.get("ANTHROPIC_API_KEY", "")}
    if provider == "subscription":
        # no key and no token of another service: Claude Code then uses its own sign-in
        return {**base, "ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""}
    if provider == "openrouter":
        return {
            **base,
            "ANTHROPIC_BASE_URL": OPENROUTER,
            "ANTHROPIC_AUTH_TOKEN": environ.get("OPENROUTER_API_KEY", ""),
            "ANTHROPIC_API_KEY": "",
            # Side calls (titles, summaries) would otherwise ask a Claude model by name.
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        }
    if provider == "local":
        return {
            **base,
            "ANTHROPIC_BASE_URL": environ.get("LOCAL_MODEL_URL", LOCAL),
            "ANTHROPIC_AUTH_TOKEN": "local",
            "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        }
    raise ValueError(f"unknown provider {provider}")


def starved(record: dict[str, Any], task: Task) -> bool:
    """A stored session that could not have answered: it looked nothing up, and its second pass was
    offered only the answer tool (as it was before an agent that read nothing kept its tools)."""
    calls = record.get("calls") or []
    # `transcript` holds the tools that ran: a refused call is in `calls` and not there. A record
    # from before the transcript was kept has no such key, and its first call decides.
    read = (
        any(e.get("tool") != task.answer_tool for e in record["transcript"] or [])
        if "transcript" in record
        else any(c.get("tool") != task.answer_tool for c in calls[:1])
    )
    return (
        bool(task.answer_tool)
        and not record.get("answers")
        and record.get("passes") == 2
        and not record.get("kept_tools")
        and not read
    )


def usage_cost(model: str, usage: dict[str, Any]) -> float:
    price_in, price_out = PRICES.get(model, (0.0, 0.0))  # a local model is free
    read = sum(
        int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )
    return (read * price_in + int(usage.get("output_tokens") or 0) * price_out) / 1_000_000


def worst_cost(model: str, system: str, prompt: str, max_turns: int) -> float:
    """Every turn re-reads the prompt and all tool output so far, and writes TURN_TOKENS[1]."""
    price_in, price_out = PRICES.get(model, (0.0, 0.0))  # a local model is free
    base = (len(system) + len(prompt)) / 2.5
    read = sum(base + turn * TURN_TOKENS[0] for turn in range(max_turns))
    return (read * price_in + max_turns * TURN_TOKENS[1] * price_out) / 1_000_000


def task_key(
    provider: str, model: str, effort: str, max_turns: int, task: Task, context: int | None = None, repeat: int = 0
) -> str:
    """A local server's context length changes the answers (a short one truncates the input), so it is
    part of a local answer's key; paid providers keep their old keys."""
    body = {
        "harness": "claude-agent-sdk",
        "provider": provider,
        "model": model,
        "effort": effort,
        "max_turns": max_turns,
        "system": task.system,
        "prompt": task.prompt,
        "tools": sorted(t.name for t in task.tools),
        "extra": task.extra,
    }
    if context is not None:
        body["context"] = context
    if repeat:
        body["repeat"] = repeat  # a second run of the same setup, to measure run-to-run noise
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


QueryFn = Callable[..., AsyncIterator[Any]]


def server_for(tools: list[Any]) -> Any:
    """The in-process MCP server that serves a task's tools to the agent."""
    from claude_agent_sdk import create_sdk_mcp_server

    return create_sdk_mcp_server(name=SERVER, tools=tools)


def _sdk_query() -> QueryFn:  # pragma: no cover - the real SDK, which starts Claude Code
    from claude_agent_sdk import query

    return query


async def _pass(query: QueryFn, prompt: str, options: Any, calls: list[dict[str, Any]]) -> tuple[Any, str | None]:
    """One query: its result message (or None) and the error Claude Code exited with, if any.
    Claude Code exits with an error after an error result (for example the turn limit)."""
    from claude_agent_sdk import AssistantMessage, ClaudeSDKError, ResultMessage, ToolUseBlock

    result: Any = None
    try:
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        calls.append({"tool": block.name.rsplit("__", 1)[-1], "input": block.input})
            elif isinstance(message, ResultMessage):
                result = message
    except ClaudeSDKError as error:
        return result, str(error)[:300]
    return result, None


async def _drive(
    task: Task, provider: str, model: str, effort: str, max_turns: int, budget: float, query: QueryFn
) -> dict[str, Any]:
    """Run the task; if the agent stops without answering, ask it once more (`task.nudge`) in the
    same session. Usage and cost are summed over both passes."""
    import dataclasses

    from claude_agent_sdk import ClaudeAgentOptions

    server = server_for(task.tools)
    options = ClaudeAgentOptions(
        system_prompt=task.system,
        tools=[],
        mcp_servers={SERVER: server, **task.servers},
        allowed_tools=[*(f"mcp__{SERVER}__{t.name}" for t in task.tools), *task.server_tools],
        strict_mcp_config=True,
        setting_sources=[],
        permission_mode="bypassPermissions",
        max_turns=max_turns,
        model=model,
        effort=effort if provider in ("anthropic", "subscription") else None,
        max_budget_usd=budget if provider == "anthropic" else None,
        env=env_for(provider, model),
    )
    calls: list[dict[str, Any]] = []
    usage: dict[str, float] = {}
    cost, turns, passes = 0.0, 0, 0
    kept_tools = False  # whether a second pass was offered every tool
    stop, said, is_error = "", "", False
    prompt: str | None = task.prompt
    while prompt is not None:
        passes += 1
        result, error = await _pass(query, prompt, options, calls)
        prompt = None
        if result is None:
            if error is None:
                raise RuntimeError("the agent ended without a result")
            # No usage was reported: the worst case is counted as spent.
            cost += 0.0 if provider in FREE else worst_cost(model, task.system, task.prompt, max_turns)
            turns += len(calls)
            stop, is_error = f"error: {error}", True
            break
        got = {k: v for k, v in (result.usage or {}).items() if isinstance(v, int | float)}
        for k, v in got.items():
            usage[k] = usage.get(k, 0) + v
        if provider not in FREE:
            cost += (result.total_cost_usd or 0.0) if provider == "anthropic" else usage_cost(model, got)
        turns += result.num_turns or 0
        stop, is_error, said = result.subtype, result.is_error, (result.result or "")[:500]
        if not got.get("output_tokens"):
            stop, is_error = f"{stop}: no tokens written", True
        elif not task.answers and task.nudge and passes == 1 and result.session_id:
            prompt = task.nudge
            # An agent that read and did not answer is offered only the answer tool, so it answers
            # instead of reading on. One that looked nothing up (an empty answer as its first call)
            # has nothing to answer from: it keeps its tools and its turns.
            read = any(c["tool"] != task.answer_tool for c in calls)
            kept_tools = not read
            few = [f"mcp__{SERVER}__{name}" for name in (task.answer_tool, *task.nudge_tools)]
            only = few if task.answer_tool and read else options.allowed_tools
            options = dataclasses.replace(
                options,
                resume=result.session_id,
                max_turns=min(max_turns, 6) if read else max_turns,
                allowed_tools=only,
            )
    return {
        "answers": task.answers,
        "calls": calls,
        "turns": turns,
        "passes": passes,
        "kept_tools": kept_tools,
        "stop": stop,
        "is_error": is_error,
        "said": said,
        "usage": usage,
        "cost_usd": round(cost + sum(task.side_cost), 6),
        "transcript": task.transcript.events if task.transcript is not None else [],
        "side_cost_usd": round(sum(task.side_cost), 6),
        "provider": provider,
        "model": model,
    }


class Runner:
    """Cache and spend for one eval run of agent tasks."""

    def __init__(
        self,
        cache: Path,
        cap_usd: float,
        provider: str,
        model: str,
        effort: str = "medium",
        max_turns: int = 30,
        query: QueryFn | None = None,
        context: int | None = None,
        repeat: int = 0,
    ):
        if provider not in PROVIDERS:
            raise ValueError(f"unknown provider {provider}")
        if model not in PRICES and provider not in FREE:
            raise ValueError(f"model {model} has no pinned price; add it to PRICES")
        self.cache, self.cap_usd, self.provider, self.model = cache, cap_usd, provider, model
        self.effort, self.max_turns, self.query, self.context = effort, max_turns, query, context
        self.repeat = repeat
        self.spent = 0.0  # paid in this run
        self.answers_cost = 0.0  # what every answer used cost when it was first paid for
        self.counts = {"cached": 0, "paid": 0, "failed": 0}
        # Sessions may run in threads (metric.name_labels workers): each holds its worst case
        # against the cap until it has finished.
        self.reserved = 0.0
        # Set by a caller whose budget is shared with other runners (the pipeline's run budget): an
        # object with take(worst) and settle(worst, cost). `settled` is what was charged to it.
        self.purse: Any = None
        self.keep_out_of_turns = False  # the pipeline's step sets it: see `run`
        # Answers stored under these (provider, model) are used before the task is asked: a run on a
        # local model keeps what a paid model already answered and asks only what is new.
        self.stored_as: list[tuple[str, str]] = []
        self.settled = 0.0
        self.lock = threading.Condition()

    def driven(self, task: Task, left: float, query: Any) -> dict[str, Any]:
        """One agent run. The agent is a process started for the task: on a busy machine it may not
        answer in time ("Control request timeout: initialize"), and nothing was asked or paid yet,
        so the task is started again, STARTS times in all."""
        for attempt in range(1, STARTS + 1):
            try:
                return asyncio.run(_drive(task, self.provider, self.model, self.effort, self.max_turns, left, query))
            except Exception as error:
                if attempt == STARTS or "timeout" not in str(error).lower():
                    raise
                print(f"agent did not start ({error}); starting it again")
        raise AssertionError("unreachable")  # pragma: no cover

    def held(self, task: Task) -> Path:
        """Where the task's session is stored, under this runner's model or one it may reuse; the
        path under its own model when it is stored under none."""
        key = task_key(self.provider, self.model, self.effort, self.max_turns, task, self.context, self.repeat)
        path = self.cache / "llm" / f"agent-{key}.json"
        for provider, model in () if path.exists() else self.stored_as:
            other = task_key(provider, model, self.effort, self.max_turns, task, None, self.repeat)
            if (self.cache / "llm" / f"agent-{other}.json").exists():
                return self.cache / "llm" / f"agent-{other}.json"
        return path

    def run(self, task: Task) -> dict[str, Any]:
        path = self.held(task)
        stored = json.loads(path.read_text()) if path.exists() else None
        if stored and starved(stored, task) and self.provider in FREE:
            stored = None  # asked again where that costs nothing: the second pass now keeps the tools
        if stored:
            with self.lock:
                self.counts["cached"] += 1
                self.answers_cost += stored["cost_usd"]
            return {**stored, "cached": True}
        # Claude Code stops a Claude run itself once it has spent max_budget_usd (the rest of the
        # cap), so a Claude task needs only some cap left; other providers need room for the worst case.
        worst = (
            0.0
            if self.provider == "anthropic" or self.provider in FREE
            else worst_cost(self.model, task.system, task.prompt, self.max_turns)
        )
        if self.provider in FREE:
            left = 0.0
        elif self.purse is not None:
            # the run's one budget, shared with every other paper's calls
            left = self.purse.take(worst)
            if left is None:
                raise BudgetExceeded(
                    f"spent ${self.spent:.2f}; this task could cost ${worst:.2f}; the run's cap is used"
                )
        else:
            with self.lock:
                # A task that fits only once the sessions running now have finished waits for them:
                # their worst case is nearly always far more than they spend. It stops when it cannot
                # fit alone.
                while self.spent + self.reserved + worst >= self.cap_usd:
                    if not self.reserved:
                        raise BudgetExceeded(
                            f"spent ${self.spent:.2f}; this task could cost ${worst:.2f}; cap ${self.cap_usd:.2f}"
                        )
                    self.lock.wait()
                self.reserved += worst
                left = self.cap_usd - self.spent - self.reserved + worst
        query = self.query or _sdk_query()
        cost = 0.0
        try:
            record = self.driven(task, left, query)
            cost = record["cost_usd"]
        finally:
            if self.provider in FREE:
                pass
            elif self.purse is not None:
                self.purse.settle(worst, cost)
                with self.lock:
                    self.settled += cost
            else:
                with self.lock:
                    self.reserved -= worst
                    self.lock.notify_all()
        with self.lock:
            self.spent += record["cost_usd"]
            self.answers_cost += record["cost_usd"]
            if not record["answers"] and not (task.empty_ok and not record["is_error"]):
                self.counts["failed"] += 1
            else:
                self.counts["paid"] += 1
        if record["is_error"]:
            from kb.pipeline.stage import Stop, out_of_credit

            if out_of_credit(RuntimeError(f"{record['stop']} {record['said']}")):
                raise Stop(f"the API account has no credit left: {record['said'] or record['stop']}")
        if not record["answers"] and not (task.empty_ok and not record["is_error"]):
            print(f"no answer ({record['stop']}): {record['said'][:300]!r}")
            # Not stored, so a later run asks again: except a run that used every turn it has. Asked
            # again with the same turns it pays the same for the same nothing (15 to 20 cents a time).
            if not (self.keep_out_of_turns and str(record["stop"]).startswith(OUT_OF_TURNS)):
                return {**record, "cached": False}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False))
        return {**record, "cached": False}
