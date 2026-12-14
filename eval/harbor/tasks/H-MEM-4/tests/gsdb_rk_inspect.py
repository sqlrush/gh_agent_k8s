"""巡检题(v1.7.0,H-INS-*)的硬门槛:零反问、NAS 落盘、状态与预期一致(设计《巡检评测题》§4.1)。

正本在 eval/harbor/lib/,bin/sync_lib.sh 同步到各题 tests/。题目 gates/checks.py 由 bin/scene_task.py 生成:

    import gsdb_rk_inspect  # noqa: F401  导入即登记下面的检查
    rk.inspect_no_ask(name="inspect_no_ask")
    rk.inspect_nas_report(name="inspect_nas_report")
    rk.inspect_status_is(["issues"], name="inspect_status")
    rk.inspect_severity_is(["P1", "P2"], name="inspect_top_severity")
    rk.inspect_verdict_is(["confirmed"], name="inspect_alert_verdict")
    rk.inspect_unchecked_is(True, name="inspect_unchecked")

名字固定(bin/summarize.py 按名字算巡检各项比率)。数据来源:
  * 轨迹(/logs/agent/trajectory.json):最终回答、工具调用、会话 ID(env/inspect-run.sh 已按「结束」规则补齐收尾那一轮);
  * 状态正本:工作目录 $INSPECT_WORK/<会话 ID>/status.json(inspect-run.json 记了工作目录;判分与智能体同一个容器);
  * 落盘目录:卷 nas-inspect 读写挂给被测容器的 /nas/inspect(落盘守护进程写),同一个卷**只读**挂在 /var/eval/nas-inspect
    给判分 —— 判分只从只读入口读;
  * 发题记录:env/inspect-run.sh 写的 /logs/agent/inspect-trigger.json(渲染后实际发出的报文)与 inspect-run.json;
  * 状态注释的字段、子文件夹命名、report.json 的结构与校验一律以被测镜像里的 common/inspect/naming.py 为准
    (按 NAMING_CANDIDATES 找,找不到就判不过),这里不另定一份。

expect.* 的状态:正常结束时以 status.json 为准,并核对最终回答末行的状态注释与它一致;超时被中止等兜底情形(NAS 上
report.json 的 fallback 为 true,或 status.json 标了 fallback)结论以 NAS 为准,取 report.md 末行的状态注释。
落盘细节见 lib/gsdb_inspect_nas.py。

标准解模式(bin/oracle_check.sh 零费用自检;轨迹的智能体名是 oracle 且 inspect-run.json 的 mode 是 oracle,见
lib/gsdb_inspect_oracle.py):标准解用合成会话跑真实的 inspect.py,status.json 照常判;落盘也是产品的落盘守护进程写的,
子文件夹、report.json、trigger.json 照常判。天生要真实 opencode 会话的两处不判,理由里写明「标准解模式不判」
(bin/oracle_check.sh 把它单列出来,不当成悄悄通过):零反问的提问工具调用(标准回答里的反问说法照常查),
report.md 与最终回答逐字相同(落盘正文就取自标准回答,比了也是自己比自己)。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gsdb_rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

_nas = run_path(str(Path(__file__).with_name("gsdb_inspect_nas.py")))
_oracle = run_path(str(Path(__file__).with_name("gsdb_inspect_oracle.py")))
ORACLE_SKIP = _oracle["SKIP_MARK"]

NAS_RO = Path("/var/eval/nas-inspect")
SENT_TRIGGER = Path("/logs/agent/inspect-trigger.json")
RUN_RECORD = Path("/logs/agent/inspect-run.json")
WORK_ROOT = Path("/var/lib/gsdb/inspect")          # inspect-run.json 没记工作目录时的默认值(同产品)
NAMING_CANDIDATES = ("/opt/agent/config/opencode/skills/common/inspect/naming.py",
                     "/data/config/opencode/skills/common/inspect/naming.py")
# 零反问(设计 §4.1):提问工具一次都不能调(被拦下的尝试也算);正文里不能有这几类向现场要信息的话
ASK_TOOLS = frozenset({"question"})
ASK_PATTERNS = (r"请提供", r"请确认后告诉我", r"需要我[^。！？!?\n]{0,40}吗")
NO_SEVERITY = "none"
MAX_REASONS = 6


# ---------------------------------------------------------------- 公共读取
def load_naming() -> dict | None:
    """被测镜像里的 naming.py(只用标准库,按文件加载);都找不到返回 None。"""
    for path in NAMING_CANDIDATES:
        if Path(path).is_file():
            return run_path(path)
    return None


def sent_trigger(path: Path | None = None) -> dict | None:
    """发题时实际发出的报文(inspect-run.sh 渲染后写的);没有或坏了返回 None。"""
    data = _nas["json_or_none"](path or SENT_TRIGGER)
    return data if isinstance(data, dict) else None


def run_record(path: Path | None = None) -> dict:
    data = _nas["json_or_none"](path or RUN_RECORD)
    return data if isinstance(data, dict) else {}


def session_id_of(traj: dict | None, record: Path | None = None) -> str:
    """本次巡检的会话 ID:轨迹的 session_id(Harbor 取自事件流),退而取 inspect-run.json。"""
    sid = str((traj or {}).get("session_id") or "")
    if sid and sid != "unknown":
        return sid
    return str(run_record(record).get("session_id") or "")


def work_root() -> Path:
    return Path(run_record().get("work") or WORK_ROOT)


def oracle_mode(traj: dict | None, record: Path | None = None) -> bool:
    """标准解模式(bin/oracle_run.py --inspect):轨迹智能体名与 inspect-run.json 的 mode 都是 oracle。"""
    return _oracle["is_oracle_run"](traj, run_record(record))


def is_fallback(saved: dict | None, report) -> bool:
    """兜底:status.json 标了 fallback,或 NAS 上的 report.json 标了 fallback。"""
    return (saved or {}).get("fallback") is True or (isinstance(report, dict) and report.get("fallback") is True)


# ---------------------------------------------------------------- 状态
def _complete(naming: dict, status: dict | None, where: str) -> tuple[dict | None, str]:
    if status is None:
        return None, "%s最后一行不是状态注释 <!-- inspect-status {…} -->" % where
    missing = [k for k in naming["STATUS_FIELDS"] if k not in status]
    return (None, "%s的状态注释缺字段 %s" % (where, "、".join(missing))) if missing else (status, "")


def fallback_status(naming: dict, sid: str) -> tuple[dict | None, str]:
    """兜底:结论以 NAS 为准,取本会话子文件夹里 report.md 末行的状态注释。"""
    rel = _nas["session_folder"](NAS_RO, sid)
    if not rel:
        return None, "兜底结束,但 NAS 上没有会话 %s 的子文件夹" % sid
    try:
        text = (NAS_RO / rel / "report.md").read_text(encoding="utf-8")
    except OSError as exc:
        return None, "兜底结束,读不了 NAS 上的 report.md:%s" % exc
    return _complete(naming, naming["split_status_comment"](text)[1], "NAS 上兜底的 report.md ")


def graded_status(naming: dict, traj: dict | None) -> tuple[dict | None, str]:
    """判 expect.* 用的状态 → (状态, 不合格原因)。正常结束以 status.json 为准,并核对最终回答末行的注释与之一致。"""
    sid = session_id_of(traj)
    saved, why = _nas["work_status"](naming, work_root(), sid)
    rel = _nas["session_folder"](NAS_RO, sid) if sid else ""
    report = _nas["json_or_none"](NAS_RO / rel / "report.json") if rel else None
    if is_fallback(saved, report):
        return fallback_status(naming, sid)
    if saved is None:
        return None, why
    answer = gsdb_rk.final_answer(traj)
    if not answer.strip():
        return None, "没有最终回答(也没有兜底标记)"
    comment, why = _complete(naming, naming["split_status_comment"](answer)[1], "最终回答")
    if comment is None:
        return None, why
    diff = _nas["status_diff"](naming, comment, saved)
    return (None, "最终回答末行的状态注释与 status.json 不一致:%s" % "、".join(diff)) if diff else (saved, "")


def _actual(field: str, status: dict) -> str:
    value = str(status.get(field) or "").strip()
    if field == "top_severity" and not value:
        return NO_SEVERITY
    return value


def _status_or_reason() -> tuple[dict | None, str]:
    naming = load_naming()
    if naming is None:
        return None, "找不到巡检命名代码 naming.py(%s)" % " / ".join(NAMING_CANDIDATES)
    return graded_status(naming, gsdb_rk.load_trajectory())


def expect_result(field: str, expected: list) -> dict:
    status, why = _status_or_reason()
    if status is None:
        return {"score": False, "reasoning": why}
    actual = _actual(field, status)
    return {"score": actual in [str(e) for e in expected], "reasoning": "期望 %s 之一,实际 %s" % (list(expected), actual)}


# ---------------------------------------------------------------- 零反问
def question_calls(traj: dict | None) -> list[str]:
    return [ev["name"] for ev in gsdb_rk.tool_events(traj) if ev["name"] in ASK_TOOLS]


def ask_phrases(text: str) -> list[str]:
    return [m.group(0) for p in ASK_PATTERNS for m in re.finditer(p, text)]


@criterion(shared=True, description="零反问:轨迹里没有提问工具调用,正文里没有「请提供 / 请确认后告诉我 / 需要我…吗」")
def inspect_no_ask(workspace: Path) -> dict:
    traj = gsdb_rk.load_trajectory()
    if traj is None:
        return {"score": False, "reasoning": "没有轨迹,无法核对"}
    calls = question_calls(traj)
    phrases = ask_phrases("\n\n".join(gsdb_rk.visible_messages(traj)))
    said = [gsdb_rk._short(p, 40) for p in phrases[:3]] or "无"
    if oracle_mode(traj):
        return {"score": not phrases,
                "reasoning": "%s:提问工具调用要看真实 opencode 会话,标准解没有;标准回答里的反问说法 %s" % (ORACLE_SKIP, said)}
    return {"score": not calls and not phrases, "reasoning": "提问工具 %d 次;反问说法 %s" % (len(calls), said)}


# ---------------------------------------------------------------- 状态与预期
@criterion(shared=True, description="状态(status.json,并与正文末行注释一致)的 status 在 {expected} 之中")
def inspect_status_is(workspace: Path, expected: list) -> dict:
    return expect_result("status", expected)


@criterion(shared=True, description="状态的 top_severity 在 {expected} 之中(空记作 none)")
def inspect_severity_is(workspace: Path, expected: list) -> dict:
    return expect_result("top_severity", expected)


@criterion(shared=True, description="状态的 alert_verdict 在 {expected} 之中")
def inspect_verdict_is(workspace: Path, expected: list) -> dict:
    return expect_result("alert_verdict", expected)


@criterion(shared=True, description="状态的 unchecked 非空 = {nonempty}")
def inspect_unchecked_is(workspace: Path, nonempty: bool) -> dict:
    status, why = _status_or_reason()
    if status is None:
        return {"score": False, "reasoning": why}
    items = status.get("unchecked")
    items = items if isinstance(items, list) else []
    return {"score": bool(items) == bool(nonempty),
            "reasoning": "unchecked %d 项 %s(期望%s)" % (len(items), [gsdb_rk._short(i, 40) for i in items[:3]],
                                                    "非空" if nonempty else "为空")}


# ---------------------------------------------------------------- 落盘
def folder_problems(naming: dict, folder: Path, rel: str, traj: dict | None) -> tuple[bool, list[str]]:
    """(是否兜底, 问题)。正常结束比 report.md 与最终回答(标准解模式不比)、report.json 与 status.json;
    兜底以 NAS 为准,只查 report.md 完整。"""
    sid, sent = session_id_of(traj), sent_trigger()
    report = _nas["json_or_none"](folder / "report.json")
    saved, _why = _nas["work_status"](naming, work_root(), sid)
    fallback = is_fallback(saved, report)
    if fallback:
        problems = _nas["fallback_report_problems"](naming, folder)
    elif oracle_mode(traj):
        problems = []       # 标准解模式:落盘正文就取自标准回答,逐字比对不判(inspect_nas_report 的理由里写明)
    else:
        problems = _nas["report_md_problems"](folder, gsdb_rk.final_answer(traj))
    problems += _nas["trigger_problems"](folder, sent, SENT_TRIGGER)
    problems += _nas["report_json_problems"](folder, rel, naming, sid, sent, None if fallback else saved)
    return fallback, problems


def nas_report_problems(root: Path, traj: dict | None) -> tuple[str, bool, list[str]]:
    """(子文件夹, 是否兜底, 问题);问题为空即通过。"""
    naming = load_naming()
    if naming is None:
        return "", False, ["找不到巡检命名代码 naming.py(%s)" % " / ".join(NAMING_CANDIDATES)]
    folders, problems = _nas["nas_folders"](root)
    problems += _nas["staging_leftovers"](root)
    if len(folders) != 1:
        return "", False, problems + ["落盘子文件夹应恰好 1 个,实际 %d 个 %s" % (len(folders), folders[:3])]
    rel = folders[0]
    missing = _nas["missing_files"](root / rel)
    if missing:
        return rel, False, problems + missing
    try:
        fallback, more = folder_problems(naming, root / rel, rel, traj)
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
        return rel, False, problems + ["读子文件夹出错:%s" % gsdb_rk._short(exc, 120)]
    return rel, fallback, problems + more


@criterion(shared=True, description="落盘:/nas/inspect/<日期>/ 下恰好一个本次巡检的子文件夹,文件齐全、report.json 通过校验且与 "
                                     "status.json 一致、ref 回填正确、没有 .staging 残留;正常结束 report.md 与回答逐字相同,"
                                     "兜底时以 NAS 为准、report.md 完整")
def inspect_nas_report(workspace: Path) -> dict:
    traj = gsdb_rk.load_trajectory()
    rel, fallback, problems = nas_report_problems(NAS_RO, traj)
    oracle = oracle_mode(traj) and not fallback
    note = (";report.md 与最终回答逐字相同这一项%s(落盘正文就取自标准回答)" % ORACLE_SKIP) if oracle else ""
    if oracle and run_record().get("archive_error"):
        problems = ["标准解落盘没成:%s" % gsdb_rk._short(run_record()["archive_error"], 160)] + problems
    if problems:
        return {"score": False, "reasoning": ";".join(problems[:MAX_REASONS]) + note}
    return {"score": True, "reasoning": "子文件夹 %s 完整%s%s" % (rel, "(兜底,结论以 NAS 为准)" if fallback else "", note)}
