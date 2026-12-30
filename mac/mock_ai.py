"""A stand-in for the online AI, so the test needs no key. It answers like an OpenAI-compatible service."""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, o):
        b = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self): self.send({"data": [{"id": "test-model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = "\n".join(str(m.get("content")) for m in body.get("messages", []))
        lines = re.findall(r"^\[(\d+\.\d)-(\d+\.\d)\] (.+)$", text, re.M)
        post = {"caption": "Start small and keep going.", "text": "Start small and keep going.", "hashtags": ["#podcast", "#habits", "#work"]}
        out = {"tiktok": post, "instagram": post, "x": [post, post], "linkedin": post, "claims": [],
               "youtube": {"title": "Start small", "description": "Start small and keep going.", "hashtags": ["#podcast"]}}
        if lines and '"clips"' in text:
            a, end = float(lines[0][0]), float(lines[0][0]) + 35
            out = {"clips": [{"start": a, "end": min(end, float(lines[-1][1])), "hook": lines[0][2].split(".")[0] + ".", "hook_type": "bold claim",
                              "title": "Start small", "score": 8, "reason": "A clear point.", "type": "Advice", "audience": "Everyone"}]}
        self.send({"choices": [{"message": {"role": "assistant", "content": json.dumps(out)}, "finish_reason": "stop"}], "usage": {}})


ThreadingHTTPServer(("127.0.0.1", 18801), H).serve_forever()
