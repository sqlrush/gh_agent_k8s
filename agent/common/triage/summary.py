"""首诊包精简 stdout 渲染器 —— 严格控制输出 ≤ 2048 字节(2 KB),全量明细走落盘文件。"""
from __future__ import annotations

from typing import List

from .pack import TriagePack

MAX_SUMMARY_BYTES = 2048


def _trim_to_limit(lines: List[str], detail_file: str, max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    tail = "\n明细文件：%s\n" % detail_file if detail_file else "\n"
    body = "\n".join(lines).rstrip() + tail
    if len(body.encode("utf-8")) <= max_bytes:
        return body

    # 优先逐行丢弃较靠后的次要条目,保住头部、证据前段与调度计划
    kept = list(lines)
    note = "…(已精简，完整明细见落盘文件)"
    while kept:
        candidate = "\n".join(kept + [note]) + tail
        if len(candidate.encode("utf-8")) <= max_bytes:
            return candidate
        kept.pop()

    # 极端兜底:按 UTF-8 字节硬截断
    raw = body.encode("utf-8")
    keep_len = max(0, max_bytes - len(tail.encode("utf-8")) - 16)
    return raw[:keep_len].decode("utf-8", errors="ignore").rstrip() + "…" + tail


def render_triage_summary(pack: TriagePack, *, max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    """渲染首诊包 stdout 摘要(严格 ≤2 KB):环境、证据 E1..En、KB 命中、停止规则与调度计划。"""
    win = "%s ~ %s" % (pack.eval_window.get("begin", "now"), pack.eval_window.get("end", "now"))
    tm = pack.time_model
    lines: List[str] = [
        "实例：%s ｜ 评估：%s ｜ 首诊耗时：%.1fs" % (pack.env_summary, win, pack.elapsed_s),
        "时间模型：主类=%s(%.1f%%) 发作=%s%s DB_TIME=%.1fms" % (
            tm.dominant_wait_class, tm.dominant_pct, tm.onset_shape,
            ("@" + tm.onset_ts) if tm.onset_ts else "", tm.db_time_ms,
        ),
    ]
    if pack.reliability.warnings:
        lines.append("可信度提醒：" + "；".join(pack.reliability.warnings[:2]))

    if pack.evidence:
        lines.append("核心证据：")
        for ev in pack.evidence[:5]:
            lines.append("- [%s] %s" % (ev.id, ev.summary[:96]))

    precs = pack.kb_hits.get("precedents") or []
    defects = pack.kb_hits.get("defects") or []
    rules = pack.kb_hits.get("rules") or []
    if precs or defects or rules:
        parts: List[str] = []
        if precs:
            p0 = precs[0]
            anti = (" 禁忌:" + "、".join(p0["anti_patterns"][:2])) if p0.get("anti_patterns") else ""
            parts.append("先例 %s(%s)%s" % (p0["id"], p0.get("conclusion") or "?", anti))
        if defects:
            parts.append("缺陷 %s(%s)" % (defects[0]["id"], defects[0].get("verdict") or "受影响"))
        if rules:
            parts.append("规范 %s" % rules[0]["id"])
        lines.append("知识库前置：" + " ｜ ".join(parts))

    stop = pack.stop_decision
    lines.append("停止评估：%s — %s" % (stop.code or "CONTINUE", stop.reason[:90]))

    plan = pack.dispatch_plan
    if plan is not None:
        lines.append("调度计划：mode=%s(上限=%d, 串行≈%.0fs, 并发≈%.0fs, 截止=%.0fs) — %s" % (
            plan.mode, plan.max_parallel, plan.serial_est_s, plan.parallel_est_s,
            plan.render_deadline_s, plan.reason[:80],
        ))
        for br in plan.branches[:3]:
            lines.append("- [%s] %s → %s (%s)" % (br.id, br.hypothesis[:40], br.skill, br.question[:48]))

    if pack.skipped_items:
        lines.append("单项降级：" + "；".join(pack.skipped_items[:2]))

    return _trim_to_limit(lines, pack.detail_file, max_bytes=max_bytes)
