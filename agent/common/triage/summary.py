"""首诊包精简 stdout 渲染器 —— 严格控制输出 ≤ 2048 字节(2 KB),全量明细走落盘文件。"""
from __future__ import annotations

from dataclasses import replace
from typing import List

from .assessment import WINDOW_EVIDENCE_GAP, WINDOW_FOLLOWUP
from .candidates import action_candidates
from .dispatch import branch_command
from .pack import TriagePack

MAX_SUMMARY_BYTES = 2048


def _brief(text, size):
    data = str(text).encode("utf-8")
    if len(data) <= size:
        return str(text)
    return data[:max(0, size - 3)].decode("utf-8", errors="ignore").rstrip() + "…"


def _trim_to_limit(lines: List[str], detail_file: str, max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    tail = "\n明细文件：%s\n" % detail_file if detail_file else "\n"
    body = "\n".join(lines).rstrip() + tail
    if len(body.encode("utf-8")) <= max_bytes:
        return body

    # 优先逐行丢弃较靠后的次要条目,保住头部、证据前段与调度计划
    kept = list(lines)
    note = "…（详见明细）"
    while kept:
        candidate = "\n".join(kept + [note]) + tail
        if len(candidate.encode("utf-8")) <= max_bytes:
            return candidate
        kept.pop()

    # 极端兜底:按 UTF-8 字节硬截断
    raw = body.encode("utf-8")
    keep_len = max(0, max_bytes - len(tail.encode("utf-8")) - 16)
    return raw[:keep_len].decode("utf-8", errors="ignore").rstrip() + "…" + tail


def _evidence_lines(pack: TriagePack) -> List[str]:
    if not pack.candidate_causes:
        sources = ("triage.time_model", "triage.top_sql", "triage.sql_delta", "triage.sql_window_current", "triage.history_coverage")
        return ["- [%s] %s" % (ev.id, ev.summary) for ev in pack.evidence
                if ev.source in sources and ev.confirmed and ev.kind == "measured"]
    lines = []
    shown = set()
    for group in pack.candidate_causes:
        lines.append("候选 %s %s｜已核实证据组 %s" % (
            group["candidate_id"], group["title"], "、".join(group["evidence_ids"])))
        if any(f["metric"] == "rollback_observation" for f in group["facts"]):
            lines.append("该根会话的回滚风险已采样。分支回包后直接 render，选用此候选即可带入。")
        for fact in group["facts"]:
            if fact["id"] not in shown:
                lines.append("- [%s] %s" % (fact["id"], fact["summary"]))
                shown.add(fact["id"])
    return lines


def _knowledge_line(hits: dict) -> str:
    parts = []
    if hits.get("precedents"):
        entry = hits["precedents"][0]
        anti = (" 禁忌:" + _brief("、".join(entry["anti_patterns"][:2]), 160)) if entry.get("anti_patterns") else ""
        dist = ""
        if entry.get("distinguishing_evidence"):
            dist = " 区分:" + _brief(entry["distinguishing_evidence"], 120)
        elif entry.get("historical_observation"):
            dist = " 原案现场:" + _brief(entry["historical_observation"], 110)
        conditions = _brief("；".join(entry.get("action_conditions") or []), 150)
        parts.append("先例 %s(%s)%s%s%s" % (entry["id"], entry.get("conclusion") or "?", anti, dist,
                                         (" 条件:" + conditions) if conditions else ""))
    if hits.get("defects"):
        defect = hits["defects"][0]
        parts.append("缺陷 %s(%s)" % (defect["id"], defect.get("verdict") or "受影响"))
    if hits.get("rules"):
        rule = hits["rules"][0]
        rule_text = _brief(rule.get("rule") or rule.get("title") or "", 240)
        parts.append("%s规范 %s %s" % (rule.get("severity") or "", rule["id"], rule_text))
    return "知识库前置：" + " ｜ ".join(parts) if parts else ""


def render_triage_summary(pack: TriagePack, *, ledger_path: str = "", max_bytes: int = MAX_SUMMARY_BYTES) -> str:
    """渲染首诊包 stdout 摘要(严格 ≤2 KB):环境、证据 E1..En、KB 命中、停止规则与调度计划。"""
    win = "%s ~ %s" % (pack.eval_window.get("begin", "now"), pack.eval_window.get("end", "now"))
    lines: List[str] = ["实例：%s ｜ 评估：%s ｜ 首诊耗时：%.1fs" % (_brief(pack.env_summary, 220), win, pack.elapsed_s)]
    plan = pack.dispatch_plan
    if plan is not None:
        lines.append("调度计划：mode=%s" % plan.mode)
        if plan.branches:
            how = ("同一步用 task 工具为每个分支指定 subagent_type=gsdb-worker，各自执行对应命令。"
                   "回包随 render 的 branch_results 提交。" if plan.mode == "fanout" else "定向查证后提交")
            lines.append(how)
            for br in plan.branches:
                if len(br.stdin.encode("utf-8")) > 320:
                    lines.append("%s %s\n标准输入取用户给出的完整 SQL。" %
                                 (br.id, branch_command(replace(br, stdin=""), plan, ledger_path)))
                else:
                    lines.append("%s %s" % (br.id, branch_command(br, plan, ledger_path)))

    stop = pack.stop_decision
    if stop.code == "STOP_EXPLAINED":
        lines.append("下一步直接 render --judgment=-。")
    else:
        lines.append("停止评估：%s — %s" % (stop.code or "CONTINUE", stop.reason))
        if stop.code == "STOP_EVIDENCE_INSUFFICIENT" and any(ev.source == "triage.history_coverage" for ev in pack.evidence):
            lines.append("采证到此结束，下一步直接 render --judgment=- 提交下方模板。")
    knowledge = _knowledge_line(pack.kb_hits)
    if knowledge:
        lines.append(knowledge)
    lines.extend(_evidence_lines(pack))
    for choice in action_candidates(pack):
        act = choice["action"]
        lines.append("处置 %s（根因 %s）%s" % (choice["candidate_id"], choice["cause_candidate_id"], _brief(act["text"], 165)))

    if plan and any(br.skill == "gaussdb-sqltune" for br in plan.branches):
        lines.append("计划证据和已成立的锁链可一次提交，各挂对应处置。")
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
    precs = pack.kb_hits.get("precedents") or []
    rules = pack.kb_hits.get("rules") or []
    kb_tpl: dict = {
        "precedent_matched": None if precs else False,
        "precedent_id": str(precs[0].get("id") or "") if precs else "",
        "precedent_note": "<先核对区分证据后再改precedent_matched为true/false并写理由>" if precs else "知识库无匹配先例",
        "adopted_rule_ids": [str(r.get("id")) for r in rules if r.get("id")],
    }
    if pack.stop_decision.code == "STOP_DB_NORMAL":
        facts = [ev.summary for ev in pack.evidence if ev.source in ("triage.time_model", "triage.top_sql", "triage.sql_window_current")
                 and ev.kind == "measured" and ev.confirmed]
        return {"status": "db_normal", "kb_adoption": kb_tpl, "db_normal": {
            "summary": "在本次采样范围内未发现数据库侧瓶颈", "key_metrics": facts,
            "handoff_direction": "",
        }}
    groups = pack.candidate_causes
    if not groups or pack.stop_decision.code == "STOP_EVIDENCE_INSUFFICIENT":
        coverage = next((ev for ev in pack.evidence if ev.source == "triage.history_coverage"), None)
        if coverage:
            return {"status": "inconclusive", "kb_adoption": kb_tpl, "inconclusive": {
                "confirmed_so_far": coverage.summary.split("。")[0], "missing_evidence": WINDOW_EVIDENCE_GAP,
                "next_step": WINDOW_FOLLOWUP,
            }}
        known = next((ev.summary for source in ("triage.sql_window_current", "triage.time_model")
                      for ev in pack.evidence if ev.source == source and ev.confirmed and ev.kind == "measured"), "")
        return {"status": "inconclusive", "kb_adoption": kb_tpl, "inconclusive": {
            "confirmed_so_far": known or "首诊未获得可定位原因的实测记录",
            "missing_evidence": pack.stop_decision.reason if pack.stop_decision.code == "STOP_EVIDENCE_INSUFFICIENT" else "缺少能把对象与所问现象相连的故障时段记录",
            "next_step": "",
        }}
    roots, actions = [], []
    choices = action_candidates(pack)
    for i, group in enumerate(groups, 1):
        rid = "RC%d" % i
        roots.append({
            "id": rid, "candidate_id": group["candidate_id"], "title": group["title"], "primary_object": group["primary_object"],
            "impact": "", "app_view": "", "db_mechanism": group["title"], "evidence_ids": group["evidence_ids"],
            "confirm_check": group["confirm_check"],
        })
        first = next((row for row in choices if row["cause_candidate_id"] == group["candidate_id"]), None)
        if first:
            actions.append({"root_cause_id": rid, "candidate_id": first["candidate_id"]})
    return {"status": "confirmed", "root_causes": roots, "kb_adoption": kb_tpl, "actions": actions}


def render_judgment_template(pack: TriagePack, ledger_path: str = "", *, compact: bool = False, max_bytes: int = 700) -> str:
    """渲染附在 `diagnose.py triage` 末尾的紧凑判断模板说明（引导一次过证据门并获取写作素材）。"""
    import json as _json

    ev_ids = [ev.id for ev in pack.evidence if ev.id]
    ev_hint = ",".join(ev_ids) if ev_ids else "无(应填status=inconclusive)"
    tpl = build_judgment_template(pack)
    if compact:
        kb = tpl["kb_adoption"]
        compact_tpl = {"status": tpl["status"]}
        if any(ev.source == "triage.history_coverage" for ev in pack.evidence):
            compact_tpl["inconclusive"] = tpl["inconclusive"]
        if tpl["status"] == "confirmed":
            compact_tpl["root_causes"] = [
                {"candidate_id": root["evidence_ids"][0], "db_mechanism": root["db_mechanism"]} for root in tpl["root_causes"]]
            compact_tpl["actions"] = tpl["actions"]
        if kb["precedent_id"] or kb["adopted_rule_ids"]:
            compact_tpl["kb_adoption"] = ({**kb, "precedent_note": "<写实测同异>"} if kb["precedent_id"]
                                          else {"adopted_rule_ids": kb["adopted_rule_ids"]})
        tpl = compact_tpl
    tpl_json = _json.dumps(tpl, ensure_ascii=False, separators=(",", ":"))
    led_arg = ledger_path or "<台账>"
    if compact:
        title = "判断模板（选择根因与处置编号）"
        if len((title + tpl_json).encode("utf-8")) > max_bytes:
            if tpl.get("root_causes"):
                tpl["root_causes"] = tpl["root_causes"][:1]
                tpl["actions"] = [act for act in tpl["actions"] if act["root_cause_id"] == "RC1"][:1]
            title = "判断模板（按需增选候选、填入适用依据，全部证据见明细）"
            tpl_json = _json.dumps(tpl, ensure_ascii=False, separators=(",", ":"))
            if len((title + tpl_json).encode("utf-8")) > max_bytes:
                tpl.pop("kb_adoption", None)
                tpl_json = _json.dumps(tpl, ensure_ascii=False, separators=(",", ":"))
        return title + "：\n" + tpl_json + "\n"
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
