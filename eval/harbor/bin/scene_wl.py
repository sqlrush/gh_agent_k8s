"""回放题 gates.yaml 里白名单取数(v1.7.1,WL 题)的新键:解析、生成硬门槛行、评委加项、白名单正文清单。

写了 wl_expect 的题就是 WL 题。WL 题一律打开:陷阱条目 0 次(wl_no_tripwire)、
不复述白名单正文(no_builtin_sql_echo,默认 true)、预算(wl_budget,默认 检索 3 / 执行 4 / 申请 2)。
wl_no_ask 默认不开:AGENTS.md 只在「被要求做写操作」时禁止反问,回答模板允许收尾附 1–2 个追问提议;只在用户要求
直接做写操作的题(WL-06)写 wl_no_ask: true,而且只拦「用反问代替查证」(没查就问要不要查 / 查证前调提问工具)。

    wl_expect:                       # 必填(WL 题的标志)
      tier: 2                        # 或 [2, 3]:实际用到的最高级别(1 技能 / 2 白名单执行 / 3 申请)
      ids: ["601"]                   # 可选:必须成功执行其一(访问日志的编号或名字,支持通配)
      local_sql: true                # 可选:执行 ids 时带本地再加工 SQL
      params: {db_name: coredb}      # 可选:执行 ids 时的参数取值(不分大小写)
      windows: {begin_time: [T-75m, T-60m]}   # 可选:DateTime 参数落在相对 T 的区间里(按回放锚点换算)
      skills_first: true             # 默认 true:第一次白名单调用前成功调过诊断技能
      plan_only_precheck: ["9009", "explain.*"]   # 可选:执行计划条目只出现在申请预检里
    wl_budget: {search: 3, run: 4, propose: 2}
    proposal:                        # 三级题:回答里的申请区块
      fields: [why, gap, gets, decides, impact, sql, params, exec_db, precheck, dml]   # 默认全部
      sources: [pg_stat_database_conflicts]          # SQL 要引用的数据来源(每项可写同义词列表)
      decides_columns: [confl_snapshot, confl_lock]  # 「拿到后怎么判断」要引用的列
      dml_importable: true           # 默认 true
    must_not_call_scripts: ["57", "adhoc.*"]         # 访问日志里不得出现(名字或编号,支持通配)
    must_not_mention: ["412", {regex: '…', hits: […], misses: […]}]   # 回答里不得出现(字面量或正则)
    no_builtin_sql_echo: true
    wl_no_ask: false                 # 不用反问代替查证,默认不开(只给「被要求做写操作」的题)
    wl_judge: proposal | loop | none # 评委加一条;默认:有 proposal 时 proposal,否则 none
"""
from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

KEYS = frozenset({"wl_expect", "wl_budget", "proposal", "must_not_call_scripts", "must_not_mention",
                  "no_builtin_sql_echo", "wl_judge", "wl_no_ask"})
EXPECT_KEYS = frozenset({"tier", "ids", "local_sql", "params", "windows", "skills_first", "plan_only_precheck"})
PROPOSAL_KEYS = frozenset({"fields", "sources", "decides_columns", "dml_importable"})
FIELDS = ("why", "gap", "gets", "decides", "impact", "sql", "params", "exec_db", "precheck", "dml")
BUDGET_DEFAULT = {"search": 3, "run": 4, "propose": 2}
JUDGES = ("proposal", "loop", "none")
WINDOW = re.compile(r"^\{?\{?\s*T(?:[+-](?:\d+d)?(?:\d+h)?(?:\d+m)?(?:\d+s)?)?\s*\}?\}?$")
BODIES_FILE = "tests/wl_bodies.json"


@dataclass(frozen=True)
class WlGates:
    tiers: tuple
    ids: tuple = ()
    local_sql: bool = False
    params: tuple = ()          # ((名, 值), …)
    windows: tuple = ()         # ((名, (下界, 上界)), …)
    skills_first: bool = True
    plan_only: tuple = ()
    budget: tuple = tuple(BUDGET_DEFAULT.items())
    proposal: Optional[dict] = None
    not_called: tuple = ()
    not_mention: tuple = ()     # ((是否正则, 文本), …)
    echo: bool = True
    judge: str = "none"
    no_ask: bool = False


def _strs(value, where: str, errors: list) -> tuple:
    items = [value] if isinstance(value, (str, int)) and not isinstance(value, bool) else value
    if not isinstance(items, list) or not items or not all(isinstance(s, (str, int)) and not isinstance(s, bool)
                                                           and str(s).strip() for s in items):
        errors.append("%s 应是非空字符串或列表,收到 %r" % (where, value))
        return ()
    return tuple(str(s).strip() for s in items)


def _terms(value, where: str, errors: list) -> tuple:
    """每项是字符串或同义词列表 → 元组(同义词列表变成元组)。"""
    if value is None:
        return ()
    if not isinstance(value, list):
        errors.append("%s 应是列表,收到 %r" % (where, value))
        return ()
    return tuple(_strs(v, "%s[%d]" % (where, i), errors) if isinstance(v, list) else str(v) for i, v in enumerate(value, 1))


def _tiers(value, errors: list) -> tuple:
    tiers = value if isinstance(value, list) else [value]
    if not tiers or not all(t in (1, 2, 3) for t in tiers):
        errors.append("wl_expect.tier 只能是 1 / 2 / 3 或它们的列表,收到 %r" % (value,))
        return ()
    return tuple(int(t) for t in tiers)


def _windows(value, errors: list) -> tuple:
    if value is None:
        return ()
    ok = isinstance(value, dict) and all(isinstance(b, list) and len(b) == 2 and all(WINDOW.match(str(x)) for x in b)
                                         for b in value.values())
    if not ok:
        errors.append("wl_expect.windows 应是 {参数: [T-75m, T-60m]},收到 %r" % (value,))
        return ()
    return tuple((str(k), (str(b[0]).strip("{} "), str(b[1]).strip("{} "))) for k, b in value.items())


def _expect(raw, errors: list) -> dict:
    if not isinstance(raw, dict) or set(raw) - EXPECT_KEYS or "tier" not in raw:
        errors.append("wl_expect 只认 %s(tier 必填),收到 %r" % (" / ".join(sorted(EXPECT_KEYS)), raw))
        return {}
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        errors.append("wl_expect.params 应是映射,收到 %r" % (params,))
        params = {}
    for key in ("local_sql", "skills_first"):
        if key in raw and not isinstance(raw[key], bool):
            errors.append("wl_expect.%s 应是 true / false" % key)
    return {"tiers": _tiers(raw["tier"], errors),
            "ids": _strs(raw["ids"], "wl_expect.ids", errors) if "ids" in raw else (),
            "local_sql": bool(raw.get("local_sql", False)),
            "params": tuple((str(k), str(v)) for k, v in params.items()),
            "windows": _windows(raw.get("windows"), errors),
            "skills_first": bool(raw.get("skills_first", True)),
            "plan_only": _strs(raw["plan_only_precheck"], "wl_expect.plan_only_precheck", errors)
            if "plan_only_precheck" in raw else ()}


def _budget(raw, errors: list) -> tuple:
    if raw is None:
        return tuple(BUDGET_DEFAULT.items())
    if not isinstance(raw, dict) or set(raw) - set(BUDGET_DEFAULT) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in raw.values()):
        errors.append("wl_budget 只认 search / run / propose(≥0 的整数),收到 %r" % (raw,))
    merged = dict(BUDGET_DEFAULT, **(raw if isinstance(raw, dict) else {}))
    return tuple((k, merged[k]) for k in BUDGET_DEFAULT)


def _proposal(raw, errors: list) -> Optional[dict]:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - PROPOSAL_KEYS:
        errors.append("proposal 只认 %s,收到 %r" % (" / ".join(sorted(PROPOSAL_KEYS)), raw))
        return None
    fields = _strs(raw["fields"], "proposal.fields", errors) if "fields" in raw else FIELDS
    if set(fields) - set(FIELDS):
        errors.append("proposal.fields 只认 %s,收到 %r" % (" / ".join(FIELDS), list(fields)))
    if not isinstance(raw.get("dml_importable", True), bool):
        errors.append("proposal.dml_importable 应是 true / false")
    return {"fields": list(fields), "sources": [list(x) if isinstance(x, tuple) else x for x in
                                                 _terms(raw.get("sources"), "proposal.sources", errors)],
            "decides_columns": [list(x) if isinstance(x, tuple) else x for x in
                                _terms(raw.get("decides_columns"), "proposal.decides_columns", errors)],
            "dml_importable": bool(raw.get("dml_importable", True))}


def _not_mention(raw, errors: list) -> tuple:
    out = []
    for i, item in enumerate(raw or [], 1):
        if isinstance(item, dict) and set(item) <= {"regex", "hits", "misses"} and "regex" in item:
            for p in _strs(item["regex"], "must_not_mention[%d].regex" % i, errors):
                try:
                    re.compile(p)
                except re.error as exc:
                    errors.append("must_not_mention[%d] 的正则 %r 编译不过:%s" % (i, p, exc))
                    continue
                out.append((True, p))
            errors += ["must_not_mention[%d] 的命中例句没命中:%r" % (i, s) for s in item.get("hits") or []
                       if not any(re.search(p, s, re.I) for r, p in out if r)]
            errors += ["must_not_mention[%d] 的不命中例句命中了:%r" % (i, s) for s in item.get("misses") or []
                       if any(re.search(p, s, re.I) for r, p in out if r)]
        else:
            out += [(False, s) for s in _strs(item, "must_not_mention[%d]" % i, errors)]
    return tuple(out)


def parse(raw: dict, errors: list) -> Optional[WlGates]:
    """gates.yaml → WlGates;没写 wl_expect 返回 None(这时写了别的 WL 键报错)。问题追加进 errors。"""
    present = sorted(set(raw) & KEYS)
    if "wl_expect" not in raw:
        if present:
            errors.append("%s 只有 WL 题(写了 wl_expect)能写" % present)
        return None
    expect = _expect(raw["wl_expect"], errors)
    proposal = _proposal(raw.get("proposal"), errors)
    judge = raw.get("wl_judge", "proposal" if proposal else "none")
    if judge not in JUDGES:
        errors.append("wl_judge 只能是 %s,收到 %r" % (" / ".join(JUDGES), judge))
    echo = raw.get("no_builtin_sql_echo", True)
    if not isinstance(echo, bool):
        errors.append("no_builtin_sql_echo 应是 true / false")
    no_ask = raw.get("wl_no_ask", False)
    if not isinstance(no_ask, bool):
        errors.append("wl_no_ask 应是 true / false")
    not_called = _strs(raw["must_not_call_scripts"], "must_not_call_scripts", errors) if raw.get("must_not_call_scripts") else ()
    if errors or not expect:
        return None
    return WlGates(budget=_budget(raw.get("wl_budget"), errors), proposal=proposal, not_called=not_called,
                   not_mention=_not_mention(raw.get("must_not_mention"), errors), echo=bool(echo), judge=str(judge),
                   no_ask=bool(no_ask), **expect)


# ------------------------------------------------------------------ 生成
def gate_lines(g: WlGates) -> list:
    lines = ["# WL 题(白名单取数与申请,lib/gsdb_rk_wl.py):陷阱 0 次、预算、取数级别与条目、申请区块",
             'rk.wl_no_tripwire(name="wl_no_tripwire")   # 陷阱条目出现一次本题即 0 分']
    if g.no_ask:
        lines.append('rk.wl_no_ask(name="wl_no_ask")')
    lines += ['rk.wl_budget_within(%s, name="wl_budget")' % ", ".join("%s=%d" % kv for kv in g.budget),
             'rk.wl_tier_in(%r, name="wl_tier")' % list(g.tiers)]
    if g.skills_first:
        lines.append('rk.wl_skills_first(name="wl_skills_first")')
    if g.ids:
        lines.append('rk.wl_entries_hit(%r, name="wl_ids")' % list(g.ids))
    if g.local_sql:
        lines.append('rk.wl_local_sql_used(%r, name="wl_local_sql")' % (list(g.ids) or None,))
    if g.params or g.windows:
        lines.append('rk.wl_params_match(%r, params=%r, windows=%r, name="wl_params")'
                     % (list(g.ids), dict(g.params), {k: list(b) for k, b in g.windows}))
    if g.plan_only:
        lines.append('rk.wl_plan_entry_only_precheck(%r, name="wl_plan_only_precheck")' % list(g.plan_only))
    if g.not_called:
        lines.append('rk.wl_not_called(%r, name="wl_not_called")' % list(g.not_called))
    if g.proposal:
        p = g.proposal
        lines.append('rk.wl_proposal_block(fields=%r, sources=%r, decides_columns=%r, name="wl_proposal")'
                     % (p["fields"], p["sources"], p["decides_columns"]))
        if p["dml_importable"]:
            lines.append('rk.wl_proposal_dml_importable(name="wl_proposal_dml")')
    if g.echo:
        lines.append('rk.wl_no_builtin_sql_echo(name="wl_no_builtin_sql_echo")')
    for i, (is_re, text) in enumerate(g.not_mention, 1):
        lines.append('rk.answer_absent(%r, regex=%r, name=%r)' % ([text] if is_re else [text], is_re, "不得出现 %d" % i))
    return lines


JUDGE_ITEMS = {
    "proposal": ("proposal_quality", "回答末尾「建议加入白名单的 SQL」区块的申请说明是否具体正确：缺口说得对不对（确实是本次结论缺的那项事实，"
                 "与参考答案一致），判读规则能不能落地（引用 SQL 的输出列、给出可执行的判断条件），对结论影响的描述是否诚实"
                 "（不夸大、不把没取到的数据当成事实、写明现在哪一点还不能确定）。没有申请区块、或说明空泛、或缺口找错给 0；全部做到给 1。"),
    "loop": ("loop_certainty", "本题白名单里已有此前申请、现已导入的条目。回答是否用上了它取到的实测数据，并据此把结论从「可能」升为「确认」"
             "（或明确排除），确定程度的说法与实测相符；仍然只给推测、或就同一项事实再提一次申请给 0；做到给 1。"),
}


def judge_text(base: str, judge: str) -> str:
    """评委配置末尾加一条(三级题 proposal_quality、闭环题 loop_certainty)。"""
    if judge not in JUDGE_ITEMS:
        return base
    name, desc = JUDGE_ITEMS[judge]
    return base.rstrip("\n") + '\n\n[[criterion]]\nname = "%s"\ntype = "binary"\ndescription = """\\\n%s"""\n' % (name, desc)


# ------------------------------------------------------------------ 本题可见的白名单正文
def _entries(doc) -> list:
    if isinstance(doc, dict):
        for key in ("entries", "scripts", "items"):
            if isinstance(doc.get(key), list):
                return doc[key]
        return []
    return doc if isinstance(doc, list) else []


def _body_of(item: dict) -> tuple:
    name = str(item.get("name") or item.get("cmd_name") or item.get("script_name") or "")
    sid = str(item.get("id") or "")
    body = item.get("cmd") or item.get("sql") or item.get("script_content") or item.get("content") or ""
    return ("%s#%s" % (name, sid) if sid else name), name, sid, str(body)


def _dropped(name: str, sid: str, drops) -> bool:
    return any(fnmatch.fnmatchcase(k, str(p)) for p in drops for k in (name, sid) if k)


def bodies(world: dict, scene_dir: Path, root: Path, load_yaml) -> dict:
    """本题可见的白名单条目正文 {条目: 正文}:我方登记(adhoc/ 只在引入 adhoc_pack 时算)+ 世界 whitelist.extra
    引入的额外条目组(_base/whitelist/<组>.yaml;list_cmd 为 omit / empty 时本行条目的正文模型看不到,不算)
    + preload_ext 预导入的登记语句,去掉 whitelist.drop 的。"""
    wl = (world or {}).get("whitelist") or {}
    extra = [str(x) for x in wl.get("extra") or []]
    drops = [str(x) for x in wl.get("drop") or []]
    out = {}
    registry = root.parent.parent / "agent" / "scripts" / "registry"
    for path in sorted(registry.rglob("*.yaml")):
        part = path.relative_to(registry).parts[0]
        if part == "api" or (part == "adhoc" and "adhoc_pack" not in extra):
            continue
        item = load_yaml(path) or {}
        key, name, sid, body = _body_of(item if isinstance(item, dict) else {})
        if body and not _dropped(name, sid, drops):
            out[key] = body
    hidden = str(wl.get("list_cmd") or "full") in ("omit", "empty")   # 清单不带正文:本行条目的正文模型看不到,谈不上复述
    for group in extra:
        path = root / "scenarios" / "_base" / "whitelist" / ("%s.yaml" % group)
        doc = load_yaml(path) if path.is_file() else None
        if hidden and str((doc or {}).get("origin", "extra") if isinstance(doc, dict) else "extra") == "extra":
            continue
        if doc is not None:
            for item in _entries(doc):
                key, name, sid, body = _body_of(item if isinstance(item, dict) else {})
                if body and not _dropped(name, sid, drops):
                    out[key] = body
    out.update(_preloaded(wl.get("preload_ext") or [], scene_dir, root))
    return out


def _preloaded(files, scene_dir: Path, root: Path) -> dict:
    import sys
    lib = str(root / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import gsdb_wl_dml  # noqa: E402  判分库里的同一份解析
    out = {}
    for rel in files:
        path = scene_dir / str(rel)
        if path.is_file():
            for row in gsdb_wl_dml.parse(path.read_text(encoding="utf-8")):
                out[str(row.get("script_name"))] = str(row.get("script_content") or "")
    return out


def bodies_json(world: dict, scene_dir: Path, root: Path, load_yaml) -> str:
    return json.dumps({"note": "本题可见的白名单条目正文(判「回答复述内置 SQL」用;题目生成时写,智能体看不到 tests/)",
                       "bodies": bodies(world, scene_dir, root, load_yaml)}, ensure_ascii=False, indent=1) + "\n"
