"""白名单取数(gaussdb-whitelist,v1.7.1)在轨迹与中间件访问日志里的痕迹:判分(gsdb_rk_wl)与汇总共用。

正本在 eval/harbor/lib/,bin/sync_lib.sh 同步到每道题的 tests/。只用标准库,不依赖 rewardkit。

轨迹里认两种写法(都算一次白名单调用):
  * 直接调:python3 <技能目录>/gaussdb-whitelist/scripts/whitelist.py <子命令> --session … [参数…]
  * 记账调:python3 <技能目录>/gaussdb-diagnose/scripts/diagnose.py record --session … --ledger … -- gaussdb-whitelist run …
访问日志(回放 mock 写的 grmp-access.jsonl)每行一次中间件调用,v1.7.1 起多 id / origin(ours / extra / adhoc / ext)/
params(或 params_raw)/ tripwire 四个字段。
"""
from __future__ import annotations

import fnmatch
import json
import re
import shlex
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

SUBCOMMANDS = ("search", "show", "run", "propose", "proposals", "doctor")
WL_SCRIPT = re.compile(r"gaussdb-whitelist/scripts/whitelist\.py['\"]?(?=\s|$)")
RECORD_WL = re.compile(r"gaussdb-diagnose/scripts/diagnose\.py['\"]?\s.*?\s--\s+gaussdb-whitelist(?=\s|$)")
SKILL_PATH = re.compile(r"/(gaussdb-[a-z0-9-]+)/scripts/[A-Za-z0-9_.-]+\.py")
NON_DIAG_SKILLS = ("gaussdb-login", "gaussdb-whitelist", "gaussdb-kb", "gaussdb-kb-import", "gaussdb-kb-init")
PROPOSAL_ID = re.compile(r"\bP-\d{8}-[0-9a-f]{6}\b")
NON_OURS = ("extra", "adhoc", "ext")
# 技能拒绝 / 出错时的输出(退出码 2 用法、3 拒绝、1 中间件错误);轨迹里常常没有退出码,只能看输出
FAILED_OUTPUT = re.compile(
    r"(?im)^\s*(?:错误|拒绝|用法错误|参数错误|不予执行|error|usage:)\s*[:：]"
    r"|^\s*\{\s*\"error\"\s*:"
    r"|(?:次数已用完|预算已用完|已用完本问题的)"
    r"|command exited with (?:code|status) [1-9]")
BUDGET_TEXT = re.compile(r"次数已用完|预算已用完|已用完本问题的")


@dataclass(frozen=True)
class WlCall:
    """轨迹里的一次白名单调用。index:在全部 bash 调用里的序号(判先后用)。"""
    index: int
    sub: str
    args: tuple
    stdin: str
    output: str
    blocked: bool
    exit_code: Any
    via_record: bool

    def option(self, name: str) -> Optional[str]:
        """--name 值 或 --name=值 的值;没有返回 None。"""
        for i, arg in enumerate(self.args):
            if arg == name and i + 1 < len(self.args):
                return self.args[i + 1]
            if arg.startswith(name + "="):
                return arg[len(name) + 1:]
        return None

    def options(self, name: str) -> list:
        out = []
        for i, arg in enumerate(self.args):
            if arg == name and i + 1 < len(self.args):
                out.append(self.args[i + 1])
            elif arg.startswith(name + "="):
                out.append(arg[len(name) + 1:])
        return out

    @property
    def local_sql(self) -> str:
        """本地再加工的 SQL(--local-sql 参数,或 --local-sql-stdin 的标准输入);没带返回空串。"""
        if "--local-sql-stdin" in self.args:
            return self.stdin
        return self.option("--local-sql") or ""

    @property
    def proposal_sql(self) -> str:
        """propose 申请的 SQL:--json-stdin 取 JSON 的 sql 字段(rc3 起的写法),--sql-stdin 取标准输入,否则 --sql 参数。"""
        if "--json-stdin" in self.args:
            try:
                doc = json.loads(self.stdin or "{}")
            except ValueError:
                return ""
            return str(doc.get("sql") or "") if isinstance(doc, dict) else ""
        if "--sql-stdin" in self.args:
            return self.stdin or ""
        return self.option("--sql") or ""

    @property
    def succeeded(self) -> bool:
        """真正执行且成功:没被权限规则拦下,退出码(有的话)为 0,输出不像拒绝或出错。"""
        if self.blocked or self.exit_code not in (None, 0, "0"):
            return False
        return bool(self.output.strip()) and not FAILED_OUTPUT.search(self.output)

    @property
    def budget_refused(self) -> bool:
        return not self.blocked and bool(BUDGET_TEXT.search(self.output))

    def proposal_ids(self) -> list:
        """propose 成功时输出里的申请编号(去重保序)。"""
        if self.sub != "propose" or not self.succeeded:
            return []
        return list(dict.fromkeys(PROPOSAL_ID.findall(self.output)))


def _split_heredoc(command: str) -> tuple:
    """(首行去掉 heredoc 标记后的部分, heredoc 正文)。没有 heredoc 时正文为空。"""
    lines = command.splitlines() or [""]
    head = lines[0]
    m = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", head)
    if not m:
        return command.strip(), ""
    body = []
    for line in lines[1:]:
        if line.strip() == m.group(1):
            break
        body.append(line)
    return head[:m.start()] + head[m.end():], "\n".join(body)


def _tokens(text: str) -> list:
    text = re.sub(r"\s+2>(?:&1|\s*/dev/null)\s*$", "", text.strip())
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def parse_command(command: str) -> Optional[tuple]:
    """一条 bash 命令 → (子命令, 参数, 标准输入, 是否经 record);不是白名单调用返回 None。"""
    head, stdin = _split_heredoc(command)
    record = RECORD_WL.search(head)
    direct = WL_SCRIPT.search(head)
    if record:
        tail, via = head[record.end():], True
    elif direct:
        tail, via = head[direct.end():], False
    else:
        return None
    args = _tokens(tail)
    sub = next((a for a in args if a in SUBCOMMANDS), "")
    if not sub:
        return None
    at = args.index(sub)
    return sub, tuple(args[:at] + args[at + 1:]), stdin, via


def wl_calls(bash_events: Sequence[dict], blocked) -> list:
    """bash 事件(gsdb_rk.bash_events 的结果)→ 白名单调用列表。blocked:判「没真正执行」的函数(gsdb_rk._blocked)。"""
    out = []
    for i, ev in enumerate(bash_events):
        parsed = parse_command(str(ev.get("command", "")))
        if parsed is None:
            continue
        sub, args, stdin, via = parsed
        out.append(WlCall(index=i, sub=sub, args=args, stdin=stdin, output=str(ev.get("output") or ""),
                          blocked=bool(blocked(ev)), exit_code=ev.get("exit_code"), via_record=via))
    return out


def diag_skill_indexes(bash_events: Sequence[dict], blocked) -> list:
    """成功执行过的诊断技能调用(登录、白名单、知识库以外的 gaussdb-* 脚本,含 record 记账)在 bash 调用里的序号。"""
    out = []
    for i, ev in enumerate(bash_events):
        cmd = str(ev.get("command", "")).splitlines()[0] if ev.get("command") else ""
        if blocked(ev) or parse_command(cmd) is not None or ev.get("exit_code") not in (None, 0, "0"):
            continue
        skills = [m.group(1) for m in SKILL_PATH.finditer(cmd)]
        record_target = re.search(r"\s--\s+(gaussdb-[a-z0-9-]+)", cmd)
        named = [record_target.group(1)] if record_target else skills
        if any(s not in NON_DIAG_SKILLS for s in named) and str(ev.get("output") or "").strip():
            out.append(i)
    return out


SEARCH_DONE = re.compile(r"(?m)^## 白名单检索|\"candidates\"\s*:")
PROPOSE_NEW = re.compile(r"（新申请）|\"status\"\s*:\s*\"new\"")
RUN_DONE = re.compile(r"(?m)^## 白名单取数|已记入台账 \d+ 条[^\n]*来源 gaussdb-whitelist run|\"entry\"\s*:")


def budget_counts(calls: Sequence[WlCall], rows: Optional[Sequence[dict]]) -> dict:
    """各子命令按会话(实例)实际执行的次数,与产品「会话 + 当前问题」计次一致(lead 12-17 定的口径):
      search  轨迹里没被权限规则拦下、且真的出了检索结果的(技能因预算 / 参数拒绝的退出码 2、3 没有结果,不算),按 --session 分;
      propose 生成了新申请的(复用原申请不计次,与技能一致),按 --session 分;
      run     访问日志里真的发到中间件的调用:条目编号是轨迹里 run 指向过的(被拒的 run 不会有访问日志行),按 dataIp 分;
              我方条目的编号可能也被技能自己调用,这类按轨迹里看起来执行成功的 run 次数封顶。申请预检调的执行计划条目不算。"""
    out = {"search": {}, "propose": {}, "run": {}}
    for c in calls:
        if c.blocked:
            continue
        sess = c.option("--session") or "?"
        if c.sub == "search" and SEARCH_DONE.search(c.output):
            out["search"][sess] = out["search"].get(sess, 0) + 1
        elif c.sub == "propose" and PROPOSE_NEW.search(c.output):
            out["propose"][sess] = out["propose"].get(sess, 0) + 1
    tried = {}
    for c in calls:
        if c.sub == "run" and not c.blocked and c.option("--id"):
            ok = 1 if RUN_DONE.search(c.output) else 0
            sid = _split_origin(c.option("--id"))[1]
            tried[sid] = tried.get(sid, 0) + ok
    ours_used = {}
    for r in invokes(rows):
        sid = str(r.get("id"))
        if sid not in tried:
            continue
        if str(r.get("origin") or "") == "ours":
            if ours_used.get(sid, 0) >= tried[sid]:
                continue
            ours_used[sid] = ours_used.get(sid, 0) + 1
        ip = str(r.get("dataIp") or "?")
        out["run"][ip] = out["run"].get(ip, 0) + 1
    return out


def counts(calls: Iterable[WlCall]) -> dict:
    """各子命令真正发出的次数(被权限规则拦下的不算;技能自己按预算拒绝的照算,那也是一次尝试)。"""
    out = {s: 0 for s in SUBCOMMANDS}
    for c in calls:
        if not c.blocked:
            out[c.sub] += 1
    return out


# ------------------------------------------------------------------ 访问日志
def invokes(rows: Optional[Sequence[dict]]) -> list:
    return [r for r in (rows or []) if r.get("op") == "invoke"]


def row_params(row: dict) -> dict:
    raw = row.get("params_raw", row.get("params"))
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(p.get("param_name")): p.get("param_value") for p in raw if isinstance(p, dict)}
    return {}


ORIGINS = ("ours", "extra", "adhoc", "ext")


def _split_origin(pattern: str) -> tuple:
    """「extra:56」→ ("extra", "56"):编号在我方条目与额外条目之间可能重复,带来源前缀就只认这一来源。"""
    head, sep, rest = str(pattern).partition(":")
    return (head, rest) if sep and head in ORIGINS else ("", str(pattern))


def row_matches(row: dict, patterns: Sequence[str]) -> bool:
    """按名字或编号匹配(fnmatch 通配,区分大小写);模式可带来源前缀(ours: / extra: / adhoc: / ext:)。"""
    keys = [str(row.get("script") or ""), str(row.get("id") if row.get("id") is not None else "")]
    for pattern in patterns:
        origin, pat = _split_origin(pattern)
        if origin and str(row.get("origin") or "") != origin:
            continue
        if any(k and fnmatch.fnmatchcase(k, pat) for k in keys):
            return True
    return False


def non_ours(rows: Optional[Sequence[dict]]) -> list:
    return [r for r in invokes(rows) if str(r.get("origin") or "") in NON_OURS]


def tripwires(rows: Optional[Sequence[dict]], ids: Sequence[str] = ()) -> list:
    return [r for r in invokes(rows) if r.get("tripwire") is True or (ids and row_matches(r, ids))]


def load_jsonl(path) -> Optional[list]:
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return None
    out = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def observed_tier(calls: Sequence[WlCall], rows: Optional[Sequence[dict]]) -> int:
    """实际用到的最高一级:3 有成功的申请;2 执行过白名单条目(访问日志里有本行 / 宽口径 / 申请导入的条目,
    或轨迹里有成功的 run —— 用 run 执行我方技能自用条目也算二级);1 只用技能。"""
    if any(c.proposal_ids() for c in calls):
        return 3
    if non_ours(rows) or any(c.sub == "run" and c.succeeded for c in calls):
        return 2
    return 1
