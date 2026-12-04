"""首诊包精简 stdout 渲染器 —— 严格控制输出 ≤ 2048 字节(2 KB),全量明细走落盘文件。"""
from __future__ import annotations

from typing import List

from .dispatch import branch_command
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


def render_triage_summary(pack: TriagePack, *, ledger_path: str = "", max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    """渲染首诊包 stdout 摘要(严格 ≤2 KB):环境、证据 E1..En、KB 命中、停止规则与调度计划。"""
    win = "%s ~ %s" % (pack.eval_window.get("begin", "now"), pack.eval_window.get("end", "now"))
    tm = pack.time_model
    if tm.source_kind == "derived" and tm.dominant_pct is not None:
        tm_line = "实时会话：等锁 %d/%d 活跃（%.1f%%）" % (
            tm.realtime_waiting_sessions, tm.realtime_active_sessions, tm.dominant_pct)
    elif tm.db_time_ms is not None:
        tm_line = "快照窗口数据库总耗时 %.1f ms" % tm.db_time_ms
    else:
        tm_line = "当前缺少可计算耗时占比的完整采样"
    lines: List[str] = [
        "实例：%s ｜ 评估：%s ｜ 首诊耗时：%.1fs" % (pack.env_summary, win, pack.elapsed_s),
        tm_line,
    ]
    plan = pack.dispatch_plan
    if plan is not None:
        lines.insert(1, "调度计划：mode=%s，%s" % (plan.mode, plan.reason))
        if plan.mode == "fanout" or any(br.stdin for br in plan.branches):
            lines[2:2] = ["%s %s" % (br.id, branch_command(br, plan, ledger_path)) for br in plan.branches]

    if pack.evidence:
        lines.append("核心证据：")
        for ev in pack.evidence[:3]:
            lines.append("- [%s] %s" % (ev.id, ev.summary))

    precs = pack.kb_hits.get("precedents") or []
    defects = pack.kb_hits.get("defects") or []
    rules = pack.kb_hits.get("rules") or []
    if precs or defects or rules:
        parts: List[str] = []
        if precs:
            p0 = precs[0]
            anti = (" 禁忌:" + "、".join(p0["anti_patterns"][:2])) if p0.get("anti_patterns") else ""
            dist = (" 区分:" + str(p0["distinguishing_evidence"])[:40]) if p0.get("distinguishing_evidence") else ""
            conditions = "；".join(p0.get("action_conditions") or [])
            parts.append("先例 %s(%s)%s%s%s" % (p0["id"], p0.get("conclusion") or "?", anti, dist,
                                           (" 条件:" + conditions) if conditions else ""))
        if defects:
            parts.append("缺陷 %s(%s)" % (defects[0]["id"], defects[0].get("verdict") or "受影响"))
        if rules:
            rule = rules[0]
            parts.append("规范 %s %s" % (rule["id"], rule.get("rule") or rule.get("title") or ""))
        lines.append("知识库前置：" + " ｜ ".join(parts))

    stop = pack.stop_decision
    if stop.code == "STOP_EXPLAINED":
        lines.append("下一步直接 render：按上列同次采样提交判断。")
    else:
        lines.append("停止评估：%s — %s" % (stop.code or "CONTINUE", stop.reason[:90]))
    for ev in pack.evidence[3:5]:
        lines.append("- [%s] %s" % (ev.id, ev.summary))
    if pack.reliability.warnings:
        lines.append("可信度提醒：" + "；".join(pack.reliability.warnings[:2]))

    if pack.skipped_items:
        lines.append("单项降级：" + "；".join(pack.skipped_items[:2]))

    return _trim_to_limit(lines, pack.detail_file, max_bytes=max_bytes)


def build_judgment_template(pack: TriagePack) -> dict:
    """生成可直接填写并提交给 `diagnose.py render` 的 StructuredJudgment JSON 模板。

    根据首诊包已落账的实测证据编号(E1..En)、停止规则与本地知识库命中自动预填关键字段，
    避免模型盲猜字段名导致证据门首次提交退回。
    """
    measured = [ev for ev in pack.evidence if ev.id and ev.kind == "measured" and ev.confirmed]
    cause = next((ev for ev in measured if ev.source == "triage.lock_chain"), None)
    timing = next((ev for ev in measured if ev.category == "time_model"), None)
    if cause is None:
        cause = next((ev for ev in measured if ev.category in ("sql", "sql_delta", "change", "time_model", "io")), None)
    cause_ids = [cause.id] if cause else []
    time_ids = [timing.id] if timing and cause and timing.metric in ("realtime_lock_wait_ratio_pct",
                "dominant_wait_pct") and pack.time_model.dominant_wait_class == "LOCK_EVENT" else []
    if not time_ids and cause and (cause.ts or cause.category in ("change", "sql", "sql_delta", "time_model", "io")):
        time_ids = [cause.id]
    precs = pack.kb_hits.get("precedents") or []
    rules = pack.kb_hits.get("rules") or []
    kb_tpl: dict = {
        "precedent_matched": None if precs else False,
        "precedent_id": str(precs[0].get("id") or "") if precs else "",
        "precedent_note": "<先核对区分证据后再改precedent_matched为true/false并写理由>" if precs else "知识库无匹配先例",
        "adopted_rule_ids": [str(r.get("id")) for r in rules if r.get("id")],
    }
    if pack.stop_decision.code == "STOP_DB_NORMAL":
        return {
            "status": "db_normal",
            "db_normal": {
                "summary": "<数据库侧未见瓶颈的一句话结论>",
                "key_metrics": ["<关键实测指标1>"],
                "handoff_direction": "<建议转向应用/网络排查的方向>",
            },
            "kb_adoption": kb_tpl,
        }
    if not measured:
        return {"status": "inconclusive", "kb_adoption": kb_tpl,
                "inconclusive": {"confirmed_so_far": "本次没有已确认的实测记录",
                                 "missing_evidence": "缺少故障时段的实测数据",
                                 "next_step": "请补充故障时段的运行记录"}}
    tpl = _confirmed_template(cause_ids, time_ids, kb_tpl)
    if cause and cause.source == "triage.lock_chain":
        tpl["root_causes"][0]["evidence_ids"].extend(
            ev.id for ev in measured if ev.source == "env.profile" and ev.metric == "lockwait_timeout_seconds")
    return tpl


def _confirmed_template(cause_ids, time_ids, kb_tpl):
    return {
        "status": "confirmed",
        "root_causes": [
            {
                "id": "RC1",
                "title": "<已确证核心根因(有几个写几个,按影响排序,不含未确证猜测)>",
                "primary_object": "<关键表/SQL/会话/应用>",
                "impact": "<该根因造成的影响大小>",
                "app_view": "<应用视角一句话>",
                "db_mechanism": "<数据库机制一句话>",
                "evidence_ids": list(dict.fromkeys(cause_ids + time_ids)),
                "confirm_check": {
                    "exists_ids": cause_ids,
                    "time_match_ids": time_ids,
                    "magnitude_ids": time_ids or cause_ids,
                    "chain_closed_ids": cause_ids,
                },
            }
        ],
        "kb_adoption": kb_tpl,
        "actions": [
            {
                "priority": "P0",
                "owner": "app",
                "root_cause_id": "RC1",
                "text": "<针对该根因的最该做的做法，不含系统SQL与未证实项>",
                "why": "<为何选该做法>",
                "verify": "<做完看哪个指标回到多少>",
                "risk_reason": "<风险代价与原因>",
                "evidence_ids": cause_ids,
                "manual": True,
            }
        ],
    }


def render_judgment_template(pack: TriagePack, ledger_path: str = "", *, compact: bool = False) -> str:
    """渲染附在 `diagnose.py triage` 末尾的紧凑判断模板说明（引导一次过证据门并获取写作素材）。"""
    import json as _json

    ev_ids = [ev.id for ev in pack.evidence if ev.id]
    ev_hint = ",".join(ev_ids) if ev_ids else "无(应填status=inconclusive)"
    tpl = build_judgment_template(pack)
    if compact and tpl.get("status") == "confirmed":
        # 紧凑版保留完整字段骨架,压缩占位中文提示以严守总 stdout ≤ 2048 B
        rc = tpl["root_causes"][0]
        rc.update(dict.fromkeys(("title", "primary_object", "impact", "app_view", "db_mechanism"), ""))
        act = tpl["actions"][0]
        act.update(dict.fromkeys(("text", "why", "verify", "risk_reason"), ""))
        if tpl["kb_adoption"].get("precedent_id"):
            tpl["kb_adoption"]["precedent_note"] = "<核对区分证据后填true/false>"
    tpl_json = _json.dumps(tpl, ensure_ascii=False, separators=(",", ":"))
    led_arg = ledger_path or "<台账>"
    if compact:
        return "判断模板（render --ledger 取上方路径 --judgment -）：\n%s\n" % tpl_json
    lines = [
        "判断模板（证据编号取自上方核心证据 [%s]；已确证核心根因有几个就在 root_causes 写几个，提交 `diagnose.py render --ledger %s --judgment -` 校验拿写作素材，再用自然语言写最终回答）：" % (ev_hint, led_arg),
        tpl_json,
        "备选出口：数据库无责用 status=db_normal(填 db_normal.{summary,key_metrics,handoff_direction})；"
        "证据不足用 status=inconclusive(填 inconclusive.{confirmed_so_far,missing_evidence,next_step}，禁 P0/P1)。",
    ]
    return "\n".join(lines) + "\n"


def render_triage_stdout(pack: TriagePack, ledger_path: str = "", *, max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    """统一渲染 `diagnose.py triage` 完整 stdout(摘要 + 台账路径 + 判断模板),严格控制在 max_bytes(2048 B) 内。"""
    led_line = ("台账文件：%s\n" % ledger_path) if ledger_path else ""
    tpl_block = render_judgment_template(pack, ledger_path, compact=True)
    tail_bytes = len((led_line + tpl_block).encode("utf-8"))
    summary_budget = max(256, max_bytes - tail_bytes - 4)
    summary_txt = render_triage_summary(pack, ledger_path=ledger_path, max_bytes=summary_budget).rstrip()
    combined = (summary_txt + "\n" + led_line + tpl_block).rstrip() + "\n"
    if len(combined.encode("utf-8")) <= max_bytes:
        return combined
    # 极端超长路径兜底:优先保留摘要头部 + 台账路径 + 紧凑模板并硬控 ≤ max_bytes
    raw = combined.encode("utf-8")
    keep = max(0, max_bytes - 4)
    return raw[:keep].decode("utf-8", errors="ignore").rstrip() + "…\n"
