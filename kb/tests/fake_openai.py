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
            data = json.dumps(out).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, calls
