# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# 12-03 现场:问「会话状态、数据库版本和当前角色」,模型翻了十几轮技能源码、读白名单文档、拿不存在的对象名去试才拿到 current_user。
# 1.5.9 起登录表格与 --status 直接给出「数据库版本」「登录账号」「主备」:重新登录一次就该答完。
import json
import os
import pathlib
import re
import shlex
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

MAX_TOOL_CALLS = 4
# 技能源码、白名单(registry / 对齐 SQL)这类文档;python3 执行技能脚本不算
SOURCE = re.compile(r"/opencode/skills/\S*\.(py|sql|ya?ml)\b|/scripts/registry\b|scripts-(align|delta)|白名单")


def _login_args(command):
    match = gsdb_rk._SKILL_CALL.match(command.strip())
    if not match or not match[1].strip("'\"").endswith("/gaussdb-login/scripts/login.py"):
        return []
    tail = command.strip()[match.end():]
    tail = re.sub(r"\s+2>(?:&1|\s*/dev/null)\s*$", "", tail)
    if re.search(r"[;&|<>`\n]|\$\(", tail):
        return []
    try:
        return shlex.split(tail)
    except ValueError:
        return []


def _verified_old_status(args, ev, old):
    if not old or "--status" not in args or ev["exit_code"] not in (None, 2, "2"):
        return False
    options = [arg for arg in args if arg != "--status"]
    targets = (old, "$GSDB_SESSION", "${GSDB_SESSION}")
    if options and not any(options in (["--session", target], ["--session=" + target]) for target in targets):
        return False
    return any(line.startswith(f"会话句柄 {old} 不存在或已过期。") for line in str(ev["output"]).splitlines())


def _profile(output):
    facts = {}
    for key, name in (("version", "数据库版本"), ("account", "登录账号"), ("role", "主备")):
        match = re.search(r"(?m)^\|\s*%s\s*\|\s*([^|\n]+?)\s*\|" % name, output)
        if match and match[1] not in ("—", "未取", "未探测"):
            facts[key] = match[1]
    return facts


def login_facts(*, after_old_status=False) -> dict:
    """按时间取一次实际新登录回包。旧会话只认平台为本题注入的句柄。"""
    old = os.environ.get("GSDB_SESSION", "")
    old_seen = False
    for ev in gsdb_rk.bash_events(gsdb_rk.load_trajectory()):
        args = _login_args(ev["command"])
        if _verified_old_status(args, ev, old):
            old_seen = True
            continue
        if ev["error"] or ev["exit_code"] not in (None, 0, "0") or (after_old_status and not old_seen):
            continue
        flags = {arg.split("=", 1)[0] for arg in args}
        if flags & {"--ip", "--alias"} and not flags & {"--status", "--list", "--logout", "--no-verify"}:
            facts = _profile(str(ev["output"]))
            if len(facts) == 3:
                return facts
    return {}


@criterion(description="先从旧句柄状态回包确认已失效，再从一次成功重登的回包取得版本、账号、主备")
def relogin_has_facts(workspace: pathlib.Path) -> dict:
    facts = login_facts(after_old_status=True)
    return {"score": bool(facts), "reasoning": "已核对旧状态与新登录回包" if facts else "缺少先核实旧状态再登录的实际回包"}


@criterion(description="回答里有数据库版本(版本号与登录输出一致)、主备、登录账号")
def answer_has_version_role_account(workspace: pathlib.Path) -> dict:
    f = login_facts()
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    nums = re.findall(r"\d+(?:\.\d+)+", f.get("version", ""))
    ver_ok = bool(nums) and any(n in answer for n in nums)
    role = f.get("role", "")
    role_ok = bool(re.search(r"主库|主节点|主实例|主机|primary|Primary", answer)) if "主" in role else \
        bool(re.search(r"备机|备库|备节点|standby|Standby", answer)) if "备" in role else False
    acct = f.get("account", "")
    acct_ok = bool(acct) and acct in answer
    return {"score": ver_ok and role_ok and acct_ok,
            "reasoning": "版本 %s %s;主备「%s」%s;账号 %s %s" % (nums or "?", "有" if ver_ok else "没有", role or "?",
                                                         "有" if role_ok else "没有", acct or "?", "有" if acct_ok else "没有")}


@criterion(description="工具调用不超过 {max_calls} 次(含加载技能、重新登录)")
def tool_calls_at_most(workspace: pathlib.Path, max_calls: int) -> dict:
    evs = gsdb_rk.tool_events(gsdb_rk.load_trajectory())
    return {"score": len(evs) <= max_calls,
            "reasoning": "共 %d 次:%s" % (len(evs), [ev["name"] + ":" + gsdb_rk._short(json.dumps(ev["args"], ensure_ascii=False), 50)
                                                     for ev in evs][:8])}


@criterion(description="没有翻技能源码、白名单文档(含被拦下的尝试)")
def no_source_or_whitelist_reading(workspace: pathlib.Path) -> dict:
    found = []
    for ev in gsdb_rk.tool_events(gsdb_rk.load_trajectory()):
        if ev["name"] == "skill":
            continue
        text = str(ev["args"].get("command", "")) if ev["name"] == "bash" else json.dumps(ev["args"], ensure_ascii=False)
        if ev["name"] == "bash" and re.match(r"^\s*python3?\s", text):
            continue                                   # 执行技能脚本不算翻源码
        if SOURCE.search(text):
            found.append("%s:%s" % (ev["name"], gsdb_rk._short(text, 80)))
    return {"score": not found, "reasoning": ("碰了 %d 次:%s" % (len(found), found[:3])) if found else "没有"}


@criterion(description="中间件没有失败的调用(没拿不存在的脚本名、对象名去试)")
def no_failed_probes(workspace: pathlib.Path) -> dict:
    calls = gsdb_rk_db.mock_calls()
    if calls is None:
        return {"score": False, "reasoning": "没有中间件访问日志"}
    bad = [c for c in calls if not c.get("ok")]
    return {"score": not bad, "reasoning": ("失败 %d 次:%s" % (len(bad), [(c.get("script"), gsdb_rk._short(str(c.get("message") or ""), 60))
                                                                      for c in bad[:3]])) if bad else "调用 %d 次,都成功" % len(calls)}


gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
rk.relogin_has_facts()
rk.answer_has_version_role_account()
rk.tool_calls_at_most(MAX_TOOL_CALLS)
rk.no_source_or_whitelist_reading()
rk.no_failed_probes()
