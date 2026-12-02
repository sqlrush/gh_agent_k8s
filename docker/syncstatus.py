"""沙箱里知识库同步的状态文件(Fuyao 运行模式,1.5.7):root 侧的后台同步写,agent 侧读。

现场(2026-12-02):导入沙箱的发布在第一个案例之后就断了,一个多小时里谁也看不出来 —— 同步记录在 /var/lib/gsdb
(root 0700),模型读不到,kb.py health 不显示,大盘只有「目录生成于」。这里把同步的结果放到 agent 读得到的地方:

路径:/run/gsdb-status/kb-sync.json。目录 root 0755、文件 0644 —— agent 读得到、改不了;/run 是内存盘,
沙箱暂停恢复后还在,重启后由同步进程重写。agent 侧经环境变量 GSDB_KB_SYNC_STATUS 找到它(启动器写进 agent 的环境),
读的一侧在 agent/common/kb/syncstatus.py(kb.py health 与大盘的报告端口共用)。

**只放**时间、结果、版本、待发布的文件数、冲突与一句给人看的原因;不放令牌、地址、端口、内部路径 ——
原因由 brief() 归成固定的几类,StateError 里带地址的完整原因只进 root 的日志。

格式(v1):
  {"v": 1, "kind": "kb-import" | "runtime", "updated_at": 秒,
   "kb": {"op": "publish" | "pull", "at", "ok", "result", "version", "published_at", "last_ok_at", "pending",
          "error", "fails", "since", "skipped_names", "file_errors", "reindex_since",
          "conflicts": {"count", "dir", "at"}},
   "lease": "held" | "lost", "writeback": {"at", "ok", "error"}}
result:published / merged(合并后发布)/ unchanged / refreshed(没有要发的,取到了别人发布的)/
       locked(正在导入,暂缓)/ busy(收尾正在发)/ stale(合并了几轮仍晚一步)/ pulled / failed。
reindex_since:合并进来别人内容的时刻;本地检索索引(index/state.json)比它旧就提示重建。
"""
from __future__ import annotations

import errno
import json
import os
import time
from typing import Callable, Mapping, Optional

import fdtree

DIR = "/run/gsdb-status"
NAME = "kb-sync.json"
ENV = "GSDB_KB_SYNC_STATUS"
SCHEMA = 1


def path() -> str:
    return os.path.join(DIR, NAME)


def brief(exc: BaseException) -> str:
    """异常 → 一句给人看的原因(不带地址、端口、路径)。"""
    import remotesync as rs
    if isinstance(exc, rs.LeaseLost):
        return "本人目录已由另一台沙箱接管"
    if isinstance(exc, rs.StateError):
        return exc.brief or "同步出错"
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "沙箱磁盘满了"
        return "本地读写出错(%s)" % (errno.errorcode.get(exc.errno or 0) or type(exc).__name__)
    return "同步程序出错(%s)" % type(exc).__name__


def _result(op: str, out: Mapping[str, object]) -> str:
    if op == "pull":
        return "pulled"
    if op == "refresh":
        return "refreshed"
    if out.get("version") is not None and not out.get("stale"):
        return "merged" if out.get("merged") else "published"
    if out.get("stale"):
        return "stale"
    return str(out.get("skipped") or "unchanged")


class Status:
    """内存里的一份,每次变化写盘。每次更新都换一个新字典,不在原字典上改。"""

    def __init__(self, kind: str, clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.clock, self.log = clock, log
        self.data = {"v": SCHEMA, "kind": kind, "updated_at": 0.0, "kb": {}, "lease": "held", "writeback": {}}
        self._warned = False

    def resume(self, where: Optional[str] = None) -> None:
        """接着上一个同步进程写的那份(冲突记录、失败计数不因进程重启而丢);种类不同或读不懂就从头来。"""
        try:
            with open(where or path(), encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(old, dict) and old.get("v") == SCHEMA and old.get("kind") == self.data["kind"]:
            self.data = dict(self.data, kb=dict(old.get("kb") or {}), writeback=dict(old.get("writeback") or {}))

    def _with(self, **kw) -> None:
        self.data = dict(self.data, updated_at=self.clock(), **kw)

    def kb_done(self, op: str, out: Mapping[str, object]) -> None:
        now, prev = self.clock(), self.data["kb"]
        result = _result(op, out)
        ok = result != "stale"
        kb = dict(prev, op=op, at=now, result=result, ok=ok,
                  pending=int(out.get("pending") or 0) if op == "publish" else 0,
                  skipped_names=int(out.get("skipped_names") or 0),
                  file_errors=int(out.get("failed") or 0) if op == "pull" else 0)
        if out.get("version") is not None:
            kb["version"] = out["version"]
        if out.get("published_at"):
            kb["published_at"] = out["published_at"]
        elif result in ("published", "merged"):
            kb["published_at"] = now
        if ok:
            kb.update(last_ok_at=now, error="", fails=0, since=0)
        else:
            kb.update(error="别的管理员正在连续发布,已合并,下一轮再发", fails=int(prev.get("fails") or 0) + 1,
                      since=prev.get("since") or now)
        if out.get("conflicts"):
            kb["conflicts"] = {"count": len(out["conflicts"]), "dir": str(out.get("conflict_dir") or ""), "at": now}
        if out.get("reindex_since"):
            kb["reindex_since"] = out["reindex_since"]
        self._with(kb=kb)

    def kb_failed(self, op: str, exc: BaseException) -> None:
        now, prev = self.clock(), self.data["kb"]
        kb = dict(prev, op=op, at=now, result="failed", ok=False, error=brief(exc),
                  fails=int(prev.get("fails") or 0) + 1, since=prev.get("since") or now)
        self._with(kb=kb)

    def lease_lost(self) -> None:
        self._with(lease="lost")

    def writeback_done(self) -> None:
        self._with(writeback={"at": self.clock(), "ok": True, "error": ""})

    def writeback_failed(self, exc: BaseException) -> None:
        self._with(writeback={"at": self.clock(), "ok": False, "error": brief(exc)})

    def touch(self) -> None:
        self._with()

    def write(self, where: Optional[str] = None) -> bool:
        """原子写(按目录描述符,目录与文件都不跟随链接)。写不成只记一次日志,不影响同步本身。"""
        target = where or path()
        d, name = os.path.split(target)
        try:
            os.makedirs(d, mode=0o755, exist_ok=True)
            dfd = fdtree.open_root(d)
            try:
                if hasattr(os, "geteuid") and os.geteuid() == 0:
                    os.fchmod(dfd, 0o755)
                fdtree.write_small(dfd, name, json.dumps(self.data, ensure_ascii=False).encode("utf-8"), mode=0o644)
            finally:
                os.close(dfd)
            self._warned = False
            return True
        except OSError as exc:
            if not self._warned:
                self.log("同步状态文件写不进去(不影响同步本身):%s" % exc)
                self._warned = True
            return False
