"""巡检发题单测用的假 opencode 会话接口与消息构造(test_inspect_session_units.py / test_inspect_run_units.py 按文件加载;不是测试)。

只实现 GET /session/{id}/message,回预先放好的消息列表;记下每次请求的 Authorization 头。消息形状按 opencode 1.18.27
(info + parts;part 带 id / messageID / type,步骤是 step-start … step-finish)。
"""
from __future__ import annotations

import http.server
import json
import threading

SID = "ses_fake00abc123"
STATUS = ('<!-- inspect-status {"folder":"2026-12-11/巡检_10.0.0.9_DAILY-20261211_094512_abc123","status":"issues",'
          '"top_severity":"P1","alert_verdict":"confirmed","needs_human":0,"unchecked":[],"elapsed_s":95,"fallback":false} -->')
DRAFT = "## 结论\n\n复制槽积压(初稿,状态注释待核对)。"
FINAL = "## 结论\n\n复制槽 cdc_slot 积压 WAL,约 6 天写满数据盘。\n\n" + STATUS


def part(mid: str, pid: str, kind: str, **extra) -> dict:
    return dict({"id": pid, "messageID": mid, "sessionID": SID, "type": kind}, **extra)


def step(mid: str, n: int, text: str = "", tool: str = "") -> list[dict]:
    """一个完整步骤的 parts:step-start、[text]、[tool]、step-finish(带 tokens)。"""
    parts = [part(mid, "prt_%s_s%d" % (mid, n), "step-start")]
    if text:
        parts.append(part(mid, "prt_%s_t%d" % (mid, n), "text", text=text, time={"start": 1765417600000 + n}))
    if tool:
        parts.append(part(mid, "prt_%s_k%d" % (mid, n), "tool", tool=tool, callID="call_%s%d" % (mid, n),
                          state={"status": "completed", "input": {"command": "x"}, "output": "ok"}))
    parts.append(part(mid, "prt_%s_f%d" % (mid, n), "step-finish", tokens={"input": 10, "output": 5}, cost=0))
    return parts


def assistant(mid: str, parts: list, completed: bool = True, error: dict | None = None, finish: str = "stop") -> dict:
    info = {"id": mid, "sessionID": SID, "role": "assistant", "finish": finish,
            "time": dict({"created": 1765417500000}, **({"completed": 1765417700000} if completed else {}))}
    if error:
        info["error"] = error
    return {"info": info, "parts": parts}


def user(mid: str, text: str) -> dict:
    return {"info": {"id": mid, "sessionID": SID, "role": "user", "time": {"created": 1765417400000}},
            "parts": [part(mid, "prt_%s_u" % mid, "text", text=text)]}


def first_round() -> list[dict]:
    """run 的事件流里有的:触发报文 + 一步工具 + 一步初稿(没有状态注释)。"""
    return [user("msg_u1", '{"instance": "10.0.0.9"}'),
            assistant("msg_a1", step("msg_a1", 1, tool="bash"), finish="tool-calls"),
            assistant("msg_a2", step("msg_a2", 2, text=DRAFT))]


def rewrite_round() -> list[dict]:
    """收尾时被要求重写的那一轮:run 已经退出,事件流里没有。"""
    return [user("msg_u2", "状态与台账核对不上,请按 status.json 重写最后一段。"),
            assistant("msg_a3", step("msg_a3", 3, text=FINAL))]


def stream_lines(messages: list[dict]) -> list[str]:
    """这些消息在 opencode run --format json 里的事件行(与 gsdb_inspect_session.missing_events 同一形状)。"""
    kinds = {"step-start": "step_start", "text": "text", "tool": "tool_use", "step-finish": "step_finish"}
    out = []
    for m in messages:
        if m["info"]["role"] != "assistant":
            continue
        out += [json.dumps({"type": kinds[p["type"]], "timestamp": 1, "sessionID": SID, "part": p}, ensure_ascii=False)
                for p in m["parts"] if p["type"] in kinds]
    return out


class Server:
    """本机假 opencode:GET /session/<SID>/message 回 messages(可随时换)。用 with 启停。"""

    def __init__(self, messages: list[dict]):
        self.messages, self.auth = messages, []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                owner.auth.append(self.headers.get("Authorization"))
                if self.path != "/session/%s/message" % SID:
                    self.send_error(404)
                    return
                body = json.dumps(owner.messages, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
