"""白名单没对齐要一眼看到:哪条脚本没登记、哪条在中间件上还是旧版本、属于哪份增量、最省事怎么对齐(v1.5.9)。

**为什么要有。** 11-30、12-03 两次现场问题都是中间件没导白名单增量:12-03 那次 health.unused_index 还是 11-25 之前的
旧 SQL,M 兼容库上布尔列取回 [B@…,健康检查只报「布尔列转换错误」,要模型去猜「请导入最新增量」。这里把信号认出来
(脚本没登记;取回的值是 Java 对象文字 [B@…,说明这条脚本还没换成输出 1/0 的新正文),写明是哪条、本版在哪份增量里
新增 / 更新过它(common/grmp/deltas.py,与 docs/delivery 的增量文件逐份核对),以及最省事的做法:执行本版交付目录里的
scripts-align.sql —— 第一部分(按脚本名更新正文)整段执行,第二部分只补没登记的那几条。

三处共用:健康检查(Guard 包住取数器,报告开头一节)、部署自检、登录(登录表格一行)。
发现过的旧脚本按实例记在本机状态目录(remember / recall):登录、自检读得到上次健康检查发现的,不用等再跑一遍才知道;
之后某次取数正常了就从记录里删掉。输出里不出现中间件地址、端口与接口路径。
"""
from __future__ import annotations

import json
import re
import time
from typing import Iterable, List, NamedTuple, Optional, Sequence

from . import deltas
from .errors import QueryError
from .values import is_java_object_text

MISSING, STALE = "missing", "stale"
_DIR = "whitelist"
_STAMP = "%Y-%m-%d %H:%M"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
SECTION_TITLE = "## 白名单没对齐"


class Finding(NamedTuple):
    script: str
    kind: str              # MISSING / STALE
    detail: str = ""       # STALE:哪一列取回了什么
    seen_at: str = ""      # 发现的时刻(本机时间)

    def to_dict(self) -> dict:
        return dict(self._asdict(), delta=delta_of(self), text=describe(self))


# ---------------------------------------------------------------- 认信号

def java_columns(rows) -> List[str]:
    """取回的行里哪些列是 [B@… 这类 Java 对象文字(值已丢失)。"""
    bad: List[str] = []
    for row in rows or []:
        if isinstance(row, dict):
            bad.extend(k for k, v in row.items() if k not in bad and is_java_object_text(v))
    return bad


def stale_finding(script: str, rows, cols: Sequence[str]) -> Finding:
    sample = next((str(r.get(c)) for r in rows or [] if isinstance(r, dict) for c in cols
                   if is_java_object_text(r.get(c))), "[B@…")
    detail = "列 %s 取回来是 %s(Java 对象文字,原值已丢失)" % ("、".join(cols), sample)
    return Finding(script, STALE, detail, time.strftime(_STAMP))


def missing_finding(script: str) -> Finding:
    return Finding(script, MISSING, "", time.strftime(_STAMP))


# ---------------------------------------------------------------- 属于哪份增量、怎么对齐

def delta_of(f: Finding) -> str:
    """没登记的:本版在哪份增量里新增;旧版本的:本版最近一次在哪份增量里更新。认不出返回空串。"""
    hits = [d.file for d in deltas.DELTAS
            if f.script in (d.added if f.kind == MISSING else d.added + d.changed)]
    if not hits:
        return ""
    return hits[0] if f.kind == MISSING else hits[-1]


def describe(f: Finding) -> str:
    """一条:哪条脚本、怎么了、属于哪份增量。"""
    d = delta_of(f)
    if f.kind == MISSING:
        return "%s:中间件白名单里没有登记%s" % (f.script, ("(本版在 %s 里新增)" % d) if d else "")
    return "%s:中间件上还是旧版本 —— %s%s" % (
        f.script, f.detail or "取回的值不对", ("；本版最近一次在 %s 里更新它" % d) if d else "")


def fix(findings: Iterable[Finding]) -> str:
    """最省事的做法:对齐 SQL,第一部分整段执行,第二部分只补没登记的那几条(点名)。"""
    missing = sorted({f.script for f in findings if f.kind == MISSING})
    second = ("第二部分(补登记)只执行这 %d 条:%s" % (len(missing), "、".join(missing))) if missing else "第二部分不用执行"
    return ("最省事的做法:请中间件团队执行本版交付目录里的 %s —— 第一部分(按脚本名更新正文)整段执行;%s。"
            "不用按顺序导各份增量" % (deltas.ALIGN, second))


def section(findings: Sequence[Finding], rerun: str = "健康检查") -> str:
    """报告开头的一节;没有发现返回空串。"""
    if not findings:
        return ""
    lines = "\n".join("- " + describe(f) for f in findings)
    return ("%s\n\n这些脚本取不到可用的数,对应的部分这次查不了(见「无法查询的部分」):\n\n%s\n\n%s。导完再跑一次%s。\n\n"
            % (SECTION_TITLE, lines, fix(findings), rerun))


def one_line(findings: Sequence[Finding], prefix: str = "") -> str:
    """登录表格 / 自检用的一格:几条怎么了 + 怎么对齐。"""
    if not findings:
        return ""
    return "%s%s。%s" % (prefix, ";".join(describe(f) for f in findings), fix(findings))


def short_reason(f: Finding) -> str:
    """取数时抛出去的那句(进各维度的「无法查询」原因):短,指向开头那一节。"""
    what = "没有登记" if f.kind == MISSING else "还是旧版本(取回的值不能用)"
    return "脚本 %s 在中间件白名单里%s,见报告开头「白名单没对齐」" % (f.script, what)


# ---------------------------------------------------------------- 取数器包一层

class StaleScriptError(QueryError):
    """脚本没登记 / 还是旧版本。是 QueryError:各技能的降级逻辑照常接住,这一部分查不了。"""

    def __init__(self, finding: Finding):
        super().__init__(short_reason(finding))
        self.finding = finding


class Guard:
    """包住取数器:跑之前看脚本登记了没有,跑完看取回的值像不像旧版本;认出来就记下并抛 StaleScriptError。
    其余属性(client、兼容模式标记等)原样透传。直连取数器没有 client(本地定义就是本版),只看取回的值。"""

    def __init__(self, inner):
        self._inner = inner
        self.found: List[Finding] = []
        self.ok: set = set()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _registered(self, script: str) -> bool:
        client = getattr(self._inner, "client", None)
        check = getattr(client, "registered", None)
        if check is None:
            return True
        try:
            return bool(check(script))
        except Exception:                       # noqa: BLE001 —— 清单取不到:让真正的取数去报真正的错
            return True

    def _note(self, f: Finding) -> Finding:
        if all(x.script != f.script for x in self.found):
            self.found.append(f)
        return f

    def run(self, script: str, values=None):
        if not self._registered(script):
            raise StaleScriptError(self._note(missing_finding(script)))
        rows = self._inner.run(script, values)
        cols = java_columns(rows)
        if cols:
            raise StaleScriptError(self._note(stale_finding(script, rows, cols)))
        self.ok.add(script)
        return rows


# ---------------------------------------------------------------- 按实例记下来(登录、自检读)

def _path(target: str):
    from ..config import state_dir
    return state_dir() / _DIR / ("%s.json" % (_SAFE.sub("-", target or "default").strip("-") or "default"))


def recall(target: str) -> List[Finding]:
    """这个实例上次发现、还没确认修好的。读不了一律当没有。"""
    try:
        data = json.loads(_path(target).read_text(encoding="utf-8"))
        return [Finding(**{k: str(x.get(k, "")) for k in Finding._fields}) for x in data if isinstance(x, dict)]
    except (OSError, ValueError, TypeError):
        return []


def _writable() -> bool:
    """与诊断日志同一规矩(client._log_raw):设了状态目录、或默认状态目录在,才落文件 —— 开发机与单测上不往别处写。"""
    import os
    from ..config import state_dir
    return bool(os.environ.get("GSDB_HOME") or os.environ.get("GDAA_HOME") or state_dir().is_dir())


def remember(target: str, found: Iterable[Finding], ok: Iterable[str] = ()) -> Optional[List[Finding]]:
    """并进记录:这次发现的加上(同名覆盖),这次取数正常的删掉。写不进去不影响主流程,返回 None。"""
    if not _writable():
        return None
    ok = set(ok)
    merged = {f.script: f for f in recall(target) if f.script not in ok}
    merged.update({f.script: f for f in found})
    items = sorted(merged.values(), key=lambda f: f.script)
    try:
        path = _path(target)
        if not items:
            if path.exists():
                path.unlink()
            return items
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps([f._asdict() for f in items], ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return None
    return items


__all__ = ["MISSING", "STALE", "Finding", "Guard", "StaleScriptError", "SECTION_TITLE", "java_columns",
           "stale_finding", "missing_finding", "delta_of", "describe", "fix", "section", "one_line",
           "short_reason", "recall", "remember"]
