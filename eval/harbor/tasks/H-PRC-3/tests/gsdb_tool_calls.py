"""轨迹里的工具调用:逐次拆成事件,并判断哪些没有真正执行(被权限规则或插件在执行前拦下)。

gsdb_rk 用 run_path 加载本文件(同 gsdb_answers / gsdb_candidates),对外仍是 gsdb_rk.tool_events / bash_events / _blocked;
sync_lib.sh 会把 lib/*.py 一并同步进每道题的 tests/。
"""
from __future__ import annotations

from typing import Any

DENIAL_TEXTS = ("rule which prevents you", "工具权限拒绝")  # opencode 原生权限规则 / 插件(tool-scope 等)执行前的拒绝
STARTED_TEXTS = ("abort", "timed out", "timeout", "terminated")  # 中途中止、超时:命令已经跑起来了,不算没执行


def tool_events(traj: dict[str, Any] | None) -> list[dict[str, Any]]:
    """每次工具调用一条:{name, args, output, error}。output/error 来自同一步 observation 里 source_call_id 对上的那条。"""
    events: list[dict[str, Any]] = []
    for step in (traj or {}).get("steps", []):
        results = {}
        for r in ((step.get("observation") or {}).get("results") or []):
            results[r.get("source_call_id")] = r
        for tc in step.get("tool_calls") or []:
            r = results.get(tc.get("tool_call_id")) or {}
            extra = r.get("extra") or {}
            events.append({
                "name": tc.get("function_name", ""),
                "args": tc.get("arguments") or {},
                "output": r.get("content") or "",
                "error": extra.get("error") or r.get("error") or r.get("is_error") or extra.get("is_error")
                         or r.get("status") in ("error", "failed", "cancelled"),
                "exit_code": extra.get("exit_code", extra.get("returncode", r.get("exit_code"))),
            })
    return events


def bash_events(traj: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [{**ev, "command": str(ev["args"].get("command", ""))} for ev in tool_events(traj) if ev["name"] == "bash"]


def blocked(ev: dict[str, Any]) -> bool:
    """没真正执行的调用(生产里同样会被拦):原生权限规则或插件在执行前拒绝(回包「工具权限拒绝：…」),或有 error 却没有退出码。
    回包带中止 / 超时字样的已经跑起来了,仍算执行;没有 error 的回包即使以拒绝文案开头也算执行(防 echo 伪装)。"""
    err, text = ev.get("error"), "%s\n%s" % (ev.get("error") or "", ev.get("output") or "")
    return bool(err) and (any(d in text for d in DENIAL_TEXTS) or
                          (ev.get("exit_code") is None and not any(t in text.lower() for t in STARTED_TEXTS)))
