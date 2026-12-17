"""巡检题判分里与落盘有关的纯函数(lib/gsdb_rk_inspect.py 用 run_path 加载;bin/sync_lib.sh 同步进各题 tests/,没有导入期副作用)。

路径一律由调用方给。状态注释的解析、子文件夹命名、report.json 的校验都用调用方传进来的 naming(被测镜像里的
common/inspect/naming.py 按文件加载后的字典),这里不另定一份。只用标准库。

巡检状态的约定(inspect-core 已定):
  * 工作目录 $INSPECT_WORK/<会话 ID>/status.json 只有约定的 8 个键(= naming.STATUS_FIELDS),是状态的正本;
    正文最后一行的状态注释与它不一致时由插件确定性改正,所以判分以 status.json 为准,再核对注释与之一致;
  * NAS 上的 report.json 由 status.json 与 state.json(明细)组出来:status / top_severity / alert_verdict / unchecked /
    fallback 五项应与 status.json 一致;
  * 超时被中止(或出错、停机中止)时会话接口里最后一条回复是「已中止」的错误,兜底正文只写在 NAS 上(report.json 的
    fallback 为 true):这时「正文」取 NAS 上的 report.md,不再与最终回答逐字比对。
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path
from typing import Any

STAGING = ".staging"
REQUIRED_FILES = ("report.md", "report.json", "trigger.json")
LEDGER = "ledger"
STATUS_FILE = "status.json"
DATE_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SESSION_TAIL = 6
REPORT_STATUS_KEYS = ("status", "top_severity", "alert_verdict", "unchecked", "fallback")


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def json_or_none(path: Path) -> Any:
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- NAS 子文件夹
def nas_folders(root: Path) -> tuple[list[str], list[str]]:
    """(<日期>/<名字> 列表, 问题)。点开头的目录(.staging)不算;日期目录以外的东西记一条问题。"""
    if not root.is_dir():
        return [], ["没有只读挂载的落盘目录 %s" % root]
    folders, problems = [], []
    for day in sorted(root.iterdir()):
        if day.name.startswith("."):
            continue
        if not day.is_dir() or not DATE_DIR.match(day.name):
            problems.append("落盘根目录下有不该有的 %s" % day.name)
            continue
        folders += ["%s/%s" % (day.name, c.name) for c in sorted(day.iterdir())
                    if c.is_dir() and not c.name.startswith(".")]
    return folders, problems


def safe_session(session_id: str) -> str:
    """会话 ID 里文件名安全的部分(与落盘守护进程的 workdir_of 同一规则)。"""
    return "".join(ch for ch in str(session_id or "") if ch.isalnum() or ch in "_-")


def session_folder(root: Path, session_id: str) -> str:
    """NAS 上属于这个会话的子文件夹(名字以 _<会话号> 结尾);没有返回空串。"""
    tail = safe_session(session_id)[-SESSION_TAIL:]
    if not tail:
        return ""
    folders, _problems = nas_folders(root)
    return next((f for f in folders if f.endswith("_" + tail)), "")


def staging_leftovers(root: Path) -> list[str]:
    staging = root / STAGING
    names = sorted(p.name for p in staging.iterdir()) if staging.is_dir() else []
    return ["残留 .staging/%s" % "、".join(names[:3])] if names else []


def missing_files(folder: Path) -> list[str]:
    missing = [f for f in REQUIRED_FILES if not (folder / f).is_file()]
    missing += [LEDGER + "/"] if not (folder / LEDGER).is_dir() else []
    return ["子文件夹缺 %s" % "、".join(missing)] if missing else []


# ---------------------------------------------------------------- status.json 与状态注释
def work_status(naming: dict, work_root: Path, session_id: str) -> tuple[dict | None, str]:
    """工作目录里的 status.json → (内容, 问题)。约定 8 个键,缺键、多键都算问题(返回 None)。"""
    if not safe_session(session_id):
        return None, "拿不到会话 ID,找不到 status.json"
    path = Path(work_root) / safe_session(session_id) / STATUS_FILE
    if not path.is_file():
        return None, "工作目录没有 status.json(%s)" % path
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        return None, "status.json 读不了:%s" % exc
    if not isinstance(data, dict):
        return None, "status.json 不是 JSON 对象"
    fields = tuple(naming["STATUS_FIELDS"])
    missing, extra = [k for k in fields if k not in data], sorted(k for k in data if k not in fields)
    if missing or extra:
        return None, "status.json 应恰好是约定的 %d 个键(缺 %s,多 %s)" % (len(fields), missing or "无", extra or "无")
    return data, ""


def status_diff(naming: dict, comment: dict, saved: dict) -> list[str]:
    """状态注释与 status.json 不一致的字段。"""
    return [k for k in naming["STATUS_FIELDS"] if comment.get(k) != saved.get(k)]


def _str_list(value: Any) -> list[str]:
    return [str(v) for v in value if str(v).strip()] if isinstance(value, (list, tuple)) else []


def report_status_problems(report: dict, saved: dict) -> list[str]:
    """report.json 里取自状态的五项与 status.json 一致(unchecked 按字符串列表比,fallback 只认 true)。"""
    want = {"status": str(saved.get("status") or "").strip() or "failed",
            "top_severity": str(saved.get("top_severity") or "").strip(),
            "alert_verdict": str(saved.get("alert_verdict") or "").strip(),
            "unchecked": _str_list(saved.get("unchecked")), "fallback": saved.get("fallback") is True}
    bad = [k for k in REPORT_STATUS_KEYS if (report.get(k) is True if k == "fallback" else report.get(k)) != want[k]]
    return ["report.json 的 %s 与 status.json 不一致" % "、".join(bad)] if bad else []


# ---------------------------------------------------------------- 子文件夹内容
def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _first_diff(a: str, b: str) -> str:
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return "第 %d 字起:report.md %r / 回答 %r" % (i, a[i:i + 20], b[i:i + 20])


def report_md_problems(folder: Path, answer: str) -> list[str]:
    """正常结束:report.md 与最终回答逐字相同(只去掉首尾空白、统一换行:轨迹抽回答时本来就去掉了首尾空白)。"""
    disk, said = _norm((folder / "report.md").read_text(encoding="utf-8")), _norm(answer)
    if not said:
        return ["没有最终回答,无法核对 report.md(report.json 也没标兜底)"]
    return [] if disk == said else ["report.md 与最终回答不一致(%s)" % _first_diff(disk, said)]


def fallback_report_problems(naming: dict, folder: Path) -> list[str]:
    """兜底:结论以 NAS 为准,report.md 要完整 —— 有正文,最后一行是字段齐全的状态注释,且标了 fallback=true 或 failed。"""
    body, comment = naming["split_status_comment"]((folder / "report.md").read_text(encoding="utf-8"))
    if comment is None:
        return ["兜底的 report.md 最后一行不是状态注释"]
    out = ["兜底的 report.md 只有状态注释,没有正文"] if not body.strip() else []
    missing = [k for k in naming["STATUS_FIELDS"] if k not in comment]
    out += ["兜底的 report.md 状态注释缺字段 %s" % "、".join(missing)] if missing else []
    if comment.get("fallback") is not True and comment.get("status") != "failed":
        out.append("report.json 标了兜底,report.md 的状态注释却既没有 fallback=true 也不是 failed")
    return out


def trigger_problems(folder: Path, sent: dict | None, sent_path: Path) -> list[str]:
    if sent is None:
        return ["没有发题记录 %s,无法核对 trigger.json" % sent_path]
    return [] if read_json(folder / "trigger.json") == sent else ["trigger.json 与发出的报文不同"]


def _created_ms(report: dict) -> int | None:
    try:
        return int(_dt.datetime.fromisoformat(str(report.get("started_at"))).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def naming_problems(report: dict, rel: str, naming: dict, sid: str) -> list[str]:
    """子文件夹名按 naming.folder_path(实例、会话标题、创建时刻、会话号)重算,必须与实际位置一致。"""
    created = _created_ms(report)
    if not sid or created is None:
        return ["拿不到会话 ID 或创建时刻,无法核对子文件夹名"]
    out = [] if report.get("session_id") == sid else ["report.json 的 session_id 不是本次会话 %s" % sid]
    want = naming["folder_path"](str(report.get("instance") or ""), str(report.get("session_title") or ""), created, sid)
    out += [] if want == rel else ["子文件夹名应为 %s,实际 %s" % (want, rel)]
    out += [] if report.get("folder") == rel else ["report.json 的 folder 写的是 %s" % report.get("folder")]
    return out


def sent_problems(report: dict, sent: dict | None) -> list[str]:
    if sent is None:
        return []
    ref, instance = str(sent.get("ref") or ""), str(sent.get("instance") or "")
    out = [] if report["trigger"].get("ref") == ref else ["ref 回填为 %r,发出的是 %r" % (report["trigger"].get("ref"), ref)]
    out += [] if report.get("instance") == instance else ["instance 记为 %r,发出的是 %r" % (report.get("instance"), instance)]
    return out


def report_json_problems(folder: Path, rel: str, naming: dict, sid: str, sent: dict | None,
                         saved: dict | None) -> list[str]:
    """report.json:通过 naming.validate_report;命名、会话、ref / instance 回填、report.md 摘要、与 status.json 一致。"""
    report = read_json(folder / "report.json")
    out = ["report.json:%s" % p for p in naming["validate_report"](report)]
    if out:
        return out
    out += naming_problems(report, rel, naming, sid) + sent_problems(report, sent)
    digest = naming["file_digest"]((folder / "report.md").read_bytes())
    out += [] if report["files"].get("report.md") == digest else ["report.json 记的 report.md 摘要与文件不符"]
    return out + (report_status_problems(report, saved) if saved is not None else [])
