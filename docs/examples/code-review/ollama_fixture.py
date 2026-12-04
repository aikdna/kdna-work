"""Exercise the code-review walkthrough with deterministic local responses."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "kdna-review-example"
JUDGMENT = "judgment:approve-on-net-code-health-improvement"
EVIDENCE_JUDGMENT = "judgment:fresh-verification-evidence-before-completion-claims"
OUTPUT = "review-notes.md"
REPORT = """# 审查结论

**批准。** 修复空清单崩溃，且新增的回归测试覆盖了该路径，代码健康度有净提升。

**合成证据。** E1 修复前复现，E2 最终提交上的回归测试通过，E3 最终提交的完整套件 48 项通过。

**边界。** 旧模块本次未改动的命名问题可另行安排。如果仍有功能缺陷，须先解决。

**采用的判断。** 「代码审查」判断系统 1.0.2 · #01 和 #19。
"""


class FixtureHandler(BaseHTTPRequestHandler):
    def reply(self, status, payload, *, stream=False):
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/x-ndjson" if stream else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self.reply(200, {"models": [{"name": MODEL, "model": MODEL}]})
        elif self.path == "/api/version":
            self.reply(200, {"version": "0.0.0"})
        else:
            self.reply(404, {"error": "unknown fixture route"})

    def do_POST(self):
        if self.path != "/api/chat":
            self.reply(404, {"error": "unknown fixture route"})
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = payload.get("messages", [])
        conversation = json.dumps(messages, ensure_ascii=False)
        message = {"role": "assistant", "content": "代码审查示例"}
        if OUTPUT in conversation and payload.get("tools"):
            if not all(marker in conversation for marker in (JUDGMENT, EVIDENCE_JUDGMENT, "代码健康度", "先红后绿")):
                self.reply(422, {"error": "Both selected judgments must reach the model."})
                return
            request_index = next(
                (index for index in range(len(messages) - 1, -1, -1)
                 if messages[index].get("role") == "user"
                 and OUTPUT in str(messages[index].get("content"))),
                len(messages),
            )
            recent = messages[request_index + 1:]
            if any(item.get("role") == "tool" for item in recent) or any(
                call.get("function", {}).get("name") == "write_file"
                for item in recent
                for call in item.get("tool_calls", [])
            ):
                message["content"] = "已提交 review-notes.md，文件记录了审查结论、依据和边界。"
            else:
                message["content"] = ""
                message["tool_calls"] = [{"function": {
                    "name": "write_file",
                    "arguments": {"path": OUTPUT, "content": REPORT},
                }}]
        self.reply(200, {"model": MODEL, "message": message, "done": True},
                   stream=payload.get("stream", False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=11435)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), FixtureHandler) as server:
        server.serve_forever()
