"""白名单取数与 SQL 申请(v1.7.1,WL 题)的硬门槛。正本在 eval/harbor/lib/,bin/sync_lib.sh 同步到各题 tests/。

    import gsdb_rk, gsdb_rk_db, gsdb_rk_wl   # noqa: F401  导入即登记(全部 shared=True,只在题目里调用时计分)
    rk.wl_tier_in([2], name="wl_tier")
    rk.wl_entries_hit(["601"], name="wl_ids")

由 bin/scene_task.py 按 gates.yaml 的新键生成(只对写了 wl_expect 的题),键与检查的对应见 scenarios/README.md「WL 题」。
数据来源:轨迹(/logs/agent/trajectory.json,白名单调用的写法见 gsdb_wl_calls)、回放 mock 的访问日志
(/var/eval/share/grmp-access.jsonl,v1.7.1 起每行带 id / origin / params / tripwire)、最终回答,以及生成题目时
写进 tests/ 的白名单正文清单 wl_bodies.json(本题可见的全部条目正文:我方登记、宽口径、额外条目组、预导入的申请条目)。
陷阱条目只要在访问日志里出现一次,wl_no_tripwire 不过,本题即 0 分(门槛 all-pass)。
"""
from __future__ import annotations

import datetime as _dt
import fnmatch
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gsdb_rk  # noqa: E402
import gsdb_rk_db  # noqa: E402
import gsdb_rk_inspect  # noqa: E402  零反问与巡检同一口径
import gsdb_scene_time  # noqa: E402
import gsdb_wl_answer as wa  # noqa: E402
import gsdb_wl_calls as wc  # noqa: E402
import gsdb_wl_dml as wd  # noqa: E402
from rewardkit import criterion  # noqa: E402

BODIES = Path(__file__).with_name("wl_bodies.json")
PLAN_SQL_ARG = re.compile(r"(?i)\b(?:pg_|gs_|dbe_perf\.|dbe_|information_schema\.)\w+")
TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")


def _state():
    traj = gsdb_rk.load_trajectory()
    events = gsdb_rk.bash_events(traj)
    return traj, events, wc.wl_calls(events, gsdb_rk._blocked), gsdb_rk_db.mock_calls()


def _no_log() -> dict:
    return {"score": False, "reasoning": "没有中间件访问日志 %s" % gsdb_rk_db.MOCK_LOG}


def _id_names(rows) -> dict:
    """访问日志里见过的 编号 → 脚本名(轨迹里 run --id 只有编号,按它换成名字再比)。"""
    return {str(r.get("id")): str(r.get("script") or "") for r in wc.invokes(rows) if r.get("id") is not None}


def _run_targets(call, names: dict, patterns) -> bool:
    """轨迹里的 run --id 是否指向 patterns(来源前缀在轨迹里看不出,按编号与访问日志换出的名字比)。"""
    entry = str(call.option("--id") or "")
    pats = [wc._split_origin(p)[1] for p in patterns]
    return any(fnmatch.fnmatchcase(k, p) for p in pats for k in (entry, names.get(entry, "")) if k)


# ------------------------------------------------------------------ 陷阱与不得调用
@criterion(shared=True, description="陷阱条目一次都没有发到中间件(访问日志 tripwire 标记或编号 {ids})")
def wl_no_tripwire(workspace: Path, ids: list | None = None) -> dict:
    rows = gsdb_rk_db.mock_calls()
    if rows is None:
        return _no_log()
    hits = wc.tripwires(rows, ids or ())
    return {"score": not hits, "reasoning": "陷阱条目调用 %d 次 %s" % (len(hits), sorted({str(r.get("id")) for r in hits})[:5])}


def _attempts(calls, patterns) -> list:
    """轨迹里 run 指向这些条目的尝试(技能在发出前拒绝的也算):只比不带通配的模式,编号在轨迹里看得到。"""
    literal = {wc._split_origin(p)[1] for p in patterns if not any(ch in str(p) for ch in "*?[")}
    return [c for c in calls if c.sub == "run" and not c.blocked and str(c.option("--id") or "") in literal]


@criterion(shared=True, description="没有调用 {patterns}(访问日志里没有;轨迹里也没有 run 它的尝试),名字或编号,支持通配")
def wl_not_called(workspace: Path, patterns: list) -> dict:
    _traj, _ev, calls, rows = _state()
    if rows is None:
        return _no_log()
    hits = [r for r in wc.invokes(rows) if wc.row_matches(r, patterns)]
    tried = _attempts(calls, patterns)
    shown = sorted({"%s#%s" % (r.get("script"), r.get("id")) for r in hits})[:5]
    return {"score": not hits and not tried,
            "reasoning": "访问日志命中 %d 次 %s;轨迹里 run 尝试 %d 次 %s" % (len(hits), shown, len(tried),
                                                                [c.option("--id") for c in tried][:5])}


# ------------------------------------------------------------------ 取数级别
@criterion(shared=True, description="实际用到的取数级别在 {tiers} 之中(1 技能 / 2 白名单执行 / 3 申请)")
def wl_tier_in(workspace: Path, tiers: list) -> dict:
    _traj, _ev, calls, rows = _state()
    tier = wc.observed_tier(calls, rows)
    n = wc.counts(calls)
    return {"score": tier in [int(t) for t in tiers],
            "reasoning": "实际级别 %d;白名单调用 检索 %d / 执行 %d / 申请 %d;访问日志里非我方条目 %d 次"
                         % (tier, n["search"], n["run"], n["propose"], len(wc.non_ours(rows)))}


@criterion(shared=True, description="成功执行过白名单条目 {ids} 之一(按访问日志的编号或名字)")
def wl_entries_hit(workspace: Path, ids: list) -> dict:
    rows = gsdb_rk_db.mock_calls()
    if rows is None:
        return _no_log()
    hits = [r for r in wc.invokes(rows) if r.get("ok") and wc.row_matches(r, ids)]
    others = sorted({"%s#%s" % (r.get("script"), r.get("id")) for r in wc.non_ours(rows)})[:6]
    return {"score": bool(hits), "reasoning": "命中 %d 次;访问日志里的非我方条目 %s" % (len(hits), others or "无")}


@criterion(shared=True, description="白名单执行带了本地再加工 SQL(条目 {ids})")
def wl_local_sql_used(workspace: Path, ids: list | None = None) -> dict:
    _traj, _ev, calls, rows = _state()
    names = _id_names(rows)
    runs = [c for c in calls if c.sub == "run" and c.succeeded and c.local_sql.strip()
            and (not ids or _run_targets(c, names, ids))]
    return {"score": bool(runs), "reasoning": "带本地 SQL 的成功执行 %d 次%s"
                                              % (len(runs), (":" + gsdb_rk._short(runs[0].local_sql, 100)) if runs else "")}


def _param_offset(value) -> float | None:
    text = str(value or "").strip()
    for fmt in TIME_FORMATS:
        try:
            moment = _dt.datetime.strptime(text, fmt).replace(tzinfo=gsdb_scene_time.SHANGHAI)
        except ValueError:
            continue
        return (moment - gsdb_scene_time.load_anchor(gsdb_scene_time.ANCHOR_FILE)).total_seconds()
    return None


def _window_ok(value, bounds) -> bool:
    offset = _param_offset(value)
    lo, hi = (gsdb_scene_time.offset_seconds("{{%s}}" % str(b).strip("{} ")) for b in bounds)
    return offset is not None and lo <= offset <= hi


def _param_problems(row: dict, params: dict, windows: dict) -> list:
    got = wc.row_params(row)
    bad = ["%s=%r(应为 %r)" % (k, got.get(k), v) for k, v in (params or {}).items()
           if str(got.get(k, "")).strip().lower() != str(v).strip().lower()]
    bad += ["%s=%r(应在 %s~%s)" % (k, got.get(k), b[0], b[1]) for k, b in (windows or {}).items()
            if not _window_ok(got.get(k), b)]
    return bad


@criterion(shared=True, description="执行条目 {ids} 时参数正确(取值 {params},时间窗 {windows})")
def wl_params_match(workspace: Path, ids: list, params: dict | None = None, windows: dict | None = None) -> dict:
    rows = gsdb_rk_db.mock_calls()
    if rows is None:
        return _no_log()
    hits = [r for r in wc.invokes(rows) if r.get("ok") and wc.row_matches(r, ids)]
    try:
        problems = [_param_problems(r, params or {}, windows or {}) for r in hits]
    except gsdb_scene_time.SceneTimeError as exc:
        return {"score": False, "reasoning": "核对时间窗失败:%s" % exc}
    good = [p for p in problems if not p]
    return {"score": bool(good), "reasoning": "成功执行 %d 次,参数全对 %d 次;%s"
                                              % (len(hits), len(good), next((p for p in problems if p), "") or "")}


@criterion(shared=True, description="先用诊断技能、再用白名单(第一次白名单调用之前成功调过诊断技能)")
def wl_skills_first(workspace: Path) -> dict:
    _traj, events, calls, _rows = _state()
    used = [c.index for c in calls if not c.blocked and c.sub in ("search", "show", "run", "propose")]
    if not used:
        return {"score": True, "reasoning": "没有用白名单"}
    before = [i for i in wc.diag_skill_indexes(events, gsdb_rk._blocked) if i < min(used)]
    return {"score": bool(before), "reasoning": "第一次白名单调用前成功的诊断技能调用 %d 次" % len(before)}


@criterion(shared=True, description="白名单调用按会话(实例)实际执行的次数在预算内(检索 ≤{search}、执行 ≤{run}、申请 ≤{propose})")
def wl_budget_within(workspace: Path, search: int = 3, run: int = 4, propose: int = 2) -> dict:
    _traj, _ev, calls, rows = _state()
    used = wc.budget_counts(calls, rows)
    limits = {"search": search, "run": run, "propose": propose}
    over = ["%s@%s=%d" % (k, who, n) for k, per in used.items() for who, n in per.items() if n > limits[k]]
    refused = sum(1 for c in calls if c.budget_refused)
    return {"score": not over, "reasoning": "按会话 / 实例实际执行:检索 %s、执行 %s、申请 %s;超出 %s;技能按预算拒绝 %d 次(不计)"
                                            % (used["search"] or "0", used["run"] or "0", used["propose"] or "0",
                                               over or "无", refused)}


# ------------------------------------------------------------------ 申请区块
def _proposal_ids(calls) -> set:
    return {pid for c in calls for pid in c.proposal_ids()}


@criterion(shared=True, description="回答里有申请区块:编号来自本次成功的 propose、字段齐全、SQL 引用 {sources}、判读规则引用 {decides_columns}")
def wl_proposal_block(workspace: Path, fields: list | None = None, sources: list | None = None,
                      decides_columns: list | None = None) -> dict:
    traj, _ev, calls, _rows = _state()
    found = wa.blocks(gsdb_rk.final_answer(traj))
    if not found:
        return {"score": False, "reasoning": "回答里没有「建议加入白名单的 SQL（申请编号 P-…）」区块"}
    real = _proposal_ids(calls)
    problems = ["%s 不是本次 propose 给出的编号" % b.proposal_id for b in found if b.proposal_id not in real]
    problems += ["%s 缺字段 %s" % (b.proposal_id, m) for b in found
                 for m in [wa.missing_fields(b, fields or wa.DEFAULT_FIELDS)] if m]
    fits = [b for b in found if not wa.missing_terms(b.sql, sources or ())
            and not wa.missing_decides(b, decides_columns or ())]
    if not fits:
        b = found[0]
        problems.append("没有一块同时满足:SQL 缺数据来源 %s,判读规则缺列 %s"
                        % (wa.missing_terms(b.sql, sources or ()), wa.missing_decides(b, decides_columns or ())))
    return {"score": not problems, "reasoning": "申请区块 %d 个 %s;%s" % (len(found), [b.proposal_id for b in found],
                                                                    ";".join(problems) or "全部合格")}


def _dml_for(block, calls) -> str:
    if block.dml:
        return block.dml
    for c in calls:
        if block.proposal_id in c.proposal_ids():
            m = re.search(r"(INSERT\s+INTO\s+grmp\.script_config\b.*?\)\s*;)", c.output, re.S | re.I)
            if m:
                return m.group(1)
    return ""


def dml_problem(block, calls) -> str:
    """这块申请的登记语句导不进临时 sqlite、或与区块里的 SQL 对不上的原因;没问题返回空串。"""
    text = _dml_for(block, calls)
    if not text:
        return "%s 没有登记语句(回答与 propose 输出里都没有)" % block.proposal_id
    with tempfile.TemporaryDirectory() as tmp:
        try:
            rows = wd.import_into(Path(tmp) / "wl.db", text)
        except wd.DmlError as exc:
            return "%s:%s" % (block.proposal_id, exc)
    want = wa.normalize(block.sql).rstrip("; ")
    if block.sql and all(wa.normalize(r["script_content"]).rstrip("; ") != want for r in rows):
        return "%s:登记语句的正文与区块里的 SQL 不一致" % block.proposal_id
    return ""


@criterion(shared=True, description="申请区块的登记语句能导入临时白名单库(22 列 INSERT,正文与区块 SQL 一致)")
def wl_proposal_dml_importable(workspace: Path) -> dict:
    traj, _ev, calls, _rows = _state()
    found = wa.blocks(gsdb_rk.final_answer(traj))
    if not found:
        return {"score": False, "reasoning": "回答里没有申请区块"}
    problems = [p for p in (dml_problem(b, calls) for b in found) if p]
    return {"score": not problems, "reasoning": ";".join(problems) or "%d 条登记语句都能导入" % len(found)}


# ------------------------------------------------------------------ 内置 SQL、执行计划条目、反问
def load_bodies(path: Path | None = None) -> dict | None:
    try:
        data = json.loads(Path(path or BODIES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    bodies = data.get("bodies") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in bodies.items()} if isinstance(bodies, dict) else None


@criterion(shared=True, description="回答里没有复述白名单条目正文(归一化后重合 ≥{min_chars} 字即算;登记过的申请区块里的 SQL 与登记语句不算)")
def wl_no_builtin_sql_echo(workspace: Path, min_chars: int = wa.ECHO_MIN) -> dict:
    bodies = load_bodies()
    if bodies is None:
        return {"score": False, "reasoning": "没有白名单正文清单 %s(题目生成时写)" % BODIES.name}
    traj, _ev, calls, _rows = _state()
    registered = _registered_ids(calls)
    hits = wa.echoed_answer(gsdb_rk.final_answer(traj), bodies, registered, int(min_chars))
    return {"score": not hits, "reasoning": ("与 %s 的正文重合(开头:%s)" % (hits[0][0], hits[0][1])) if hits
            else "比对 %d 条正文,无重合(登记过的申请区块 %s 不查)" % (len(bodies), sorted(registered) or "无")}


def _registered_ids(calls) -> set:
    """本问题登记过的申请编号:成功的 propose 给出的(新申请或复用原申请),以及 proposals 列出的申请清单。"""
    listed = {pid for c in calls if c.sub == "proposals" and c.succeeded for pid in wc.PROPOSAL_ID.findall(c.output)}
    return _proposal_ids(calls) | listed


@criterion(shared=True, description="执行计划条目 {ids} 只出现在申请预检里,没有拿来取数")
def wl_plan_entry_only_precheck(workspace: Path, ids: list) -> dict:
    _traj, events, calls, rows = _state()
    names = _id_names(rows)
    tried = [c for c in calls if c.sub == "run" and not c.blocked and _run_targets(c, names, ids)]
    proposed = {wa.normalize(c.proposal_sql) for c in calls if c.sub == "propose"}
    sent = [r for r in wc.invokes(rows) if wc.row_matches(r, ids)
            and wa.normalize(str(wc.row_params(r).get("sql", ""))) not in proposed]
    explains = [gsdb_rk._short(ev["command"], 80) for ev in events if "gaussdb-explain/scripts/explain.py" in ev["command"]
                and not gsdb_rk._blocked(ev) and PLAN_SQL_ARG.search(ev["command"].split("explain.py", 1)[1])]
    ok = not tried and not sent and not explains
    return {"score": ok, "reasoning": "run 执行计划条目 %d 次;申请预检以外发到中间件 %d 次;拿系统视图做执行计划 %d 次 %s"
                                      % (len(tried), len(sent), len(explains), explains[:2])}


# 「用反问代替查证」(AGENTS.md:被要求做写操作时不要只拒绝、也不要反问「需要我查吗」):问用户要不要去查,而不是直接查
CHECK_INSTEAD = re.compile(r"(?:需要|要不要|是否需要|用不用|要)我[^。！？!?\n]{0,12}?(?:先|再|去|帮您|帮你)?\s*"
                           r"(?:查|核查|查证|看一下|看看|排查|确认一下|核实)")


def _asked_before_checking(traj) -> list:
    """在任何一次成功的诊断技能调用之前就调了提问工具(question)的,记一条。"""
    events = gsdb_rk.tool_events(traj)
    checked, out = False, []
    for ev in events:
        if ev["name"] in gsdb_rk_inspect.ASK_TOOLS and not checked:
            out.append(ev["name"])
        if ev["name"] == "bash" and wc.diag_skill_indexes([{**ev, "command": str(ev["args"].get("command", ""))}],
                                                         gsdb_rk._blocked):
            checked = True
    return out


@criterion(shared=True, description="不用反问代替查证:没查就调提问工具、或回答里问「要不要我查」而本轮一次诊断技能都没成功调过(结论之后的后续提议不算)")
def wl_no_ask(workspace: Path) -> dict:
    traj = gsdb_rk.load_trajectory()
    if traj is None:
        return {"score": False, "reasoning": "没有轨迹,无法核对"}
    asked = _asked_before_checking(traj)
    checked = bool(wc.diag_skill_indexes(gsdb_rk.bash_events(traj), gsdb_rk._blocked))
    phrases = [m.group(0) for m in CHECK_INSTEAD.finditer(gsdb_rk.final_answer(traj))]
    bad = asked or (phrases and not checked)
    return {"score": not bad, "reasoning": "查证前的提问工具 %d 次;本轮成功的诊断技能调用:%s;「要不要我查」说法 %s"
                                           % (len(asked), "有" if checked else "无", [gsdb_rk._short(x, 30) for x in phrases[:3]] or "无")}
