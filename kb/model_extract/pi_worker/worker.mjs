// Hosts one pi coding-agent session (the @earendil-works/pi-coding-agent TypeScript SDK) for the
// Python harness, which talks to it over JSON-RPC on stdio: one JSON object per line.
//
// This is a language boundary, not a CLI wrapper: pi's SDK runs in this process, and every tool it
// can call is a proxy that sends the call to the Python harness and returns its answer. pi's own
// bash, read, write and edit tools are switched off, so commands and file access run in Python
// under harness_common's policy and default-deny sandbox. Nothing is discovered from disk: no
// extensions, skills, prompt templates, context files or stored settings; sessions are in memory.
//
// Python -> worker: {"id": 1, "method": "run", "params": {cwd, agentDir, model, apiKey, systemPrompt, prompt, tools, maxToolCalls}}
//                   {"id": "<call id>", "result": {"text": "...", "image": "<png base64>", "isError": false}}
// worker -> Python: {"id": "<call id>", "method": "tool", "params": {"name": "...", "args": {...}}}
//                   {"method": "usage", "params": {...}}   (one per completed assistant message)
//                   {"id": 1, "result": {"final": "...", "stopReason": "...", "error": null}}
import readline from "node:readline";

const pending = new Map();
let nextCall = 0;

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function callPython(name, args) {
  const id = `c${++nextCall}`;
  return new Promise((resolve) => {
    pending.set(id, resolve);
    send({ id, method: "tool", params: { name, args } });
  });
}

async function run(params) {
  const { createAgentSession, createExtensionRuntime, ModelRuntime, SessionManager, SettingsManager, defineTool } = await import(
    "@earendil-works/pi-coding-agent"
  );
  const { Type } = await import("typebox");

  const modelRuntime = await ModelRuntime.create({ authPath: `${params.agentDir}/auth.json`, modelsPath: `${params.agentDir}/models.json` });
  // A catalogue model (for example google/gemini-3.1-flash-lite) uses pi's own provider and prices.
  const model = params.modelRef ? modelRuntime.getModel(params.modelRef.provider, params.modelRef.id) : params.model;
  if (!model) throw new Error(`model ${JSON.stringify(params.modelRef)} is not in pi's catalogue`);
  await modelRuntime.setRuntimeApiKey(model.provider, params.apiKey);

  const tools = params.tools.map((t) =>
    defineTool({
      name: t.name,
      label: t.name,
      description: t.description,
      parameters: Type.Unsafe(t.parameters),
      async execute(_toolCallId, args) {
        const r = await callPython(t.name, args);
        const content = [{ type: "text", text: r.text ?? "" }];
        if (r.image) content.push({ type: "image", data: r.image, mimeType: "image/png" });
        if (r.isError) throw new Error(r.text ?? "tool error");
        return { content, details: {} };
      },
    }),
  );

  const resourceLoader = {
    getExtensions: () => ({ extensions: [], errors: [], runtime: createExtensionRuntime() }),
    getSkills: () => ({ skills: [], diagnostics: [] }),
    getPrompts: () => ({ prompts: [], diagnostics: [] }),
    getThemes: () => ({ themes: [], diagnostics: [] }),
    getAgentsFiles: () => ({ agentsFiles: [] }),
    getSystemPrompt: () => params.systemPrompt,
    getSystemPromptSource: () => undefined,
    getAppendSystemPrompt: () => [],
    getAppendSystemPromptSources: () => [],
    extendResources: () => {},
    reload: async () => {},
  };
  const settingsManager = SettingsManager.inMemory({ compaction: { enabled: true }, retry: { enabled: true, maxRetries: 3 } });

  const { session } = await createAgentSession({
    cwd: params.cwd,
    agentDir: params.agentDir,
    model,
    thinkingLevel: params.thinkingLevel ?? "off",
    modelRuntime,
    resourceLoader,
    noTools: "builtin",
    tools: params.tools.map((t) => t.name),
    customTools: tools,
    sessionManager: SessionManager.inMemory(params.cwd),
    settingsManager,
  });

  let toolCalls = 0;
  let final = "";
  let stopReason = null;
  session.subscribe((event) => {
    if (event.type === "tool_execution_start") {
      toolCalls += 1;
      if (toolCalls > params.maxToolCalls) session.abort();
    }
    if (event.type === "message_end" && event.message?.role === "assistant") {
      const m = event.message;
      stopReason = m.stopReason ?? stopReason;
      const text = (m.content || []).filter((c) => c.type === "text").map((c) => c.text).join(" ");
      if (text) final = text;
      if (m.usage) send({ method: "usage", params: { usage: m.usage, model: m.model, provider: m.provider, stopReason: m.stopReason, errorMessage: m.errorMessage ?? null } });
    }
  });
  try {
    await session.prompt(params.prompt);
    return { final: final.slice(0, 2000), stopReason, toolCalls, activeTools: session.getActiveToolNames(), error: null };
  } catch (err) {
    return { final: final.slice(0, 2000), stopReason, toolCalls, activeTools: session.getActiveToolNames(), error: String(err?.message ?? err) };
  } finally {
    session.dispose();
  }
}

const rl = readline.createInterface({ input: process.stdin });
rl.on("line", async (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (msg.method === "run") {
    let result;
    try {
      result = await run(msg.params);
    } catch (err) {
      result = { final: "", error: String(err?.stack ?? err) };
    }
    send({ id: msg.id, result });
    rl.close();
    process.exit(0);
  } else if (pending.has(msg.id)) {
    const resolve = pending.get(msg.id);
    pending.delete(msg.id);
    resolve(msg.result ?? { text: "no result", isError: true });
  }
});
