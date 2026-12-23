import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { vi } from "vitest";

export type ScriptRun = { out: string; err: string; code: number | null; error: unknown };

/** Runs a script that does its work when imported (a command's entry file), inside this process so
 * its lines are measured: in folder `cwd`, with the given arguments and environment, with
 * console output collected and `process.exit` turned into the returned code. */
export async function runScript(
  file: string,
  options: {
    cwd?: string;
    args?: string[];
    env?: Record<string, string | undefined>;
    /** For a script whose work outlasts its import by more than a few turns of the event loop:
     * keep waiting, up to ten seconds, until this says the script has finished. */
    until?: (seen: { out: string; err: string; code: number | null }) => boolean;
  } = {},
): Promise<ScriptRun> {
  const absolute = path.resolve(file);
  const before = { cwd: process.cwd(), argv: process.argv, env: { ...process.env } };
  const out: string[] = [];
  const err: string[] = [];
  const say = (into: string[]) => (...parts: unknown[]) => void into.push(parts.map(String).join(" "));
  const spies = [
    vi.spyOn(console, "log").mockImplementation(say(out)),
    vi.spyOn(console, "error").mockImplementation(say(err)),
    vi.spyOn(console, "warn").mockImplementation(say(err)),
    vi.spyOn(process.stdout, "write").mockImplementation(((text: string) => (out.push(String(text).replace(/\n$/, "")), true)) as never),
    vi.spyOn(process.stderr, "write").mockImplementation(((text: string) => (err.push(String(text).replace(/\n$/, "")), true)) as never),
    vi.spyOn(process, "exit").mockImplementation(((code?: number) => {
      throw new Exit(code ?? 0);
    }) as never),
  ];
  let code: number | null = null;
  let error: unknown = null;
  // A script that ends with main().catch(...process.exit(1)) rejects after the import settles.
  const late = (reason: unknown) => {
    if (reason instanceof Exit) code = reason.code;
    else error = reason;
  };
  // The runner's own listeners would report that rejection as an error of the test.
  const others = process.listeners("unhandledRejection");
  process.removeAllListeners("unhandledRejection");
  process.on("unhandledRejection", late);
  try {
    if (options.cwd) process.chdir(options.cwd);
    process.argv = [before.argv[0], absolute, ...(options.args ?? [])];
    for (const [name, value] of Object.entries(options.env ?? {})) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    vi.resetModules();
    await import(/* @vite-ignore */ absolute);
    for (let turn = 0; turn < 20; turn++) await new Promise((resolve) => setImmediate(resolve));
    const finished = () => options.until!({ out: out.join("\n"), err: err.join("\n"), code: code ?? (process.exitCode ? Number(process.exitCode) : null) });
    for (let waited = 0; options.until && error === null && !finished() && waited < 2000; waited++) await new Promise((resolve) => setTimeout(resolve, 5));
  } catch (caught) {
    late(caught);
  } finally {
    // A script may set the exit code and return instead of exiting.
    if (code === null && process.exitCode) code = Number(process.exitCode);
    process.exitCode = undefined;
    process.off("unhandledRejection", late);
    for (const listener of others) process.on("unhandledRejection", listener);
    process.chdir(before.cwd);
    process.argv = before.argv;
    for (const name of Object.keys(process.env)) if (!(name in before.env)) delete process.env[name];
    Object.assign(process.env, before.env);
    for (const spy of spies) spy.mockRestore();
  }
  return { out: out.join("\n"), err: err.join("\n"), code, error };
}

class Exit extends Error {
  constructor(readonly code: number) {
    super(`exit ${code}`);
  }
}

/** A temporary folder holding the given files (path to text), removed by the caller or the OS. */
export function folderWith(files: Record<string, string>): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "script-"));
  for (const [name, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    fs.writeFileSync(path.join(root, name), text);
  }
  return root;
}

/** What a child process would have reported for the run: its exit status and what it wrote to stderr. */
export function asProcess(run: ScriptRun): { status: number; stderr: string; stdout: string } {
  const failed = run.error !== null;
  const reason = run.error instanceof Error ? run.error.message : String(run.error);
  return { status: failed ? 1 : (run.code ?? 0), stderr: failed ? [run.err, reason].filter(Boolean).join("\n") : run.err, stdout: run.out };
}
