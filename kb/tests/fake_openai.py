"""A scripted OpenAI-compatible chat server for offline harness tests: each request gets the next scripted tool call."""
import json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def serve(script):
    calls = {"n": 0, "requests": []}
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls["requests"].append(body)
            i = min(calls["n"], len(script) - 1); calls["n"] += 1
            step = script[i]
            msg = {"role": "assistant", "content": step.get("content")}
            if "tool" in step:
                msg["tool_calls"] = [{"id": f"call_{i}", "type": "function", "function": {"name": step["tool"], "arguments": json.dumps(step["args"])}}]
            out = {"id": f"r{i}", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
                   "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if "tool" in step else "stop"}],
                   "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "cost": 0.001}}
            if body.get("stream"):
                delta = {"role": "assistant"}
                if msg.get("content"):
                    delta["content"] = msg["content"]
                if msg.get("tool_calls"):
                    delta["tool_calls"] = [{**tc, "index": 0} for tc in msg["tool_calls"]]
                chunks = [{"id": out["id"], "object": "chat.completion.chunk", "created": out["created"], "model": out["model"],
                           "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                          {"id": out["id"], "object": "chat.completion.chunk", "created": out["created"], "model": out["model"],
                           "choices": [{"index": 0, "delta": {}, "finish_reason": out["choices"][0]["finish_reason"]}], "usage": out["usage"]}]
                data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
                return
            data = json.dumps(out).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, calls
