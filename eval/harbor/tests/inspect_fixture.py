"""巡检判分单测的共用夹具(test_inspect_gates_units.py / test_inspect_nas_units.py 按文件加载;本文件不是测试)。

宿主机没有 rewardkit:注入透明桩,按文件加载 gsdb_rk / gsdb_rk_inspect(加载完还原 sys.modules / sys.path)。
状态注释、子文件夹名、report.json 一律用仓库里巡检编排的 agent/common/inspect/naming.py 现做 —— 判分以它为准,
两边对不上时单测就会失败。工作目录的 status.json 按约定只放 8 个键。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from runpy import run_path
from unittest import mock

HARBOR = Path(__file__).resolve().parents[1]
LIB = HARBOR / "lib"
NAMING_PY = HARBOR.parents[1] / "agent" / "common" / "inspect" / "naming.py"
SID = "ses_4b1c9a2e7f3a9c"
CREATED_MS = 1796953512000          # 2026-12-11 09:45:12 +08:00
TRIGGER = {"instance": "10.0.0.9", "db": "coredb", "source": "调度平台", "ref": "DAILY-20261211"}
TITLE = "DAILY-20261211"
BODY = "## 结论\n\n复制槽 cdc_slot 积压 WAL,约 6 天写满数据盘。\n\n"
FALLBACK_BODY = "## 巡检未完成(超时兜底)\n\n已取到的证据:复制槽 cdc_slot 积压 WAL。结论不完整,需人工复核。\n\n"
FALLBACK = {"status": "failed", "top_severity": "", "alert_verdict": "n/a", "fallback": True,
            "unchecked": ["本次巡检未完成,全部检查项"]}


def _load_lib():
    names = ("rewardkit", "gsdb_rk", "gsdb_rk_inspect")
    saved_modules, saved_path = {k: sys.modules.get(k) for k in names}, list(sys.path)
    if saved_modules["rewardkit"] is None:
        stub = types.ModuleType("rewardkit")
        stub.criterion = lambda fn=None, **_kw: fn if callable(fn) else (lambda f: f)
        sys.modules["rewardkit"] = stub
    try:
        mods = {}
        for name in names[1:]:
            spec = importlib.util.spec_from_file_location(name, LIB / (name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            mods[name] = mod
        return mods["gsdb_rk"], mods["gsdb_rk_inspect"]
    finally:
        for key, value in saved_modules.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
        sys.path[:] = saved_path


gsdb_rk, rki = _load_lib()
naming = run_path(str(NAMING_PY))


def status_dict(sid: str = SID, **over) -> dict:
    status = {"folder": naming["folder_path"](TRIGGER["instance"], TITLE, CREATED_MS, sid), "status": "issues",
              "top_severity": "P1", "alert_verdict": "n/a", "needs_human": 1, "unchecked": [], "elapsed_s": 120,
              "fallback": False}
    status.update(over)
    return status


def status_line(**over) -> str:
    return naming["render_status_comment"](status_dict(**over))


def answer(**over) -> str:
    return BODY + status_line(**over)


def fallback_text(**over) -> str:
    return FALLBACK_BODY + status_line(**dict(FALLBACK, **over))


def trajectory(text: str, tools=(), messages=(), sid=SID) -> dict:
    steps = [{"source": "user", "message": json.dumps(TRIGGER, ensure_ascii=False)}]
    steps += [{"source": "agent", "message": m} for m in messages]
    for i, name in enumerate(tools):
        steps.append({"source": "agent", "tool_calls": [{"tool_call_id": "c%d" % i, "function_name": name, "arguments": {}}],
                      "observation": {"results": [{"source_call_id": "c%d" % i, "content": "ok"}]}})
    steps.append({"source": "agent", "message": text})
    return {"session_id": sid, "steps": steps}


def make_folder(nas: Path, text: str, trigger=TRIGGER, title=TITLE, sid=SID, ledger=True, fallback=False) -> str:
    """照落盘守护进程(inspectlib/assemble.compose)的做法落一个子文件夹。"""
    rel = naming["folder_path"](trigger["instance"], title, CREATED_MS, sid)
    folder = nas / rel
    folder.mkdir(parents=True)
    trig = json.dumps(trigger, ensure_ascii=False).encode("utf-8")
    (folder / "report.md").write_text(text, encoding="utf-8")
    (folder / "trigger.json").write_bytes(trig)
    if ledger:
        (folder / "ledger").mkdir()
        (folder / "ledger" / "ledger.jsonl").write_text("{}\n", encoding="utf-8")
    _body, status = naming["split_status_comment"](text)
    report = naming["build_report"](
        folder=rel, session_id=sid, session_title=title, trigger=trigger, status=status or {}, started_ms=CREATED_MS,
        finished_ms=CREATED_MS + 120000, image="gaussdb-agent-inspect:test", fallback=fallback,
        files={"report.md": naming["file_digest"](text.encode("utf-8")), "trigger.json": naming["file_digest"](trig),
               "ledger/": 1 if ledger else 0})
    (folder / "report.json").write_bytes(naming["dumps_report"](report))
    return rel


class Env:
    """临时轨迹、只读落盘目录、工作目录、发题记录,打到两个模块的路径常量上。"""

    def __init__(self, tmp: Path, traj: dict, sent=TRIGGER):
        self.tmp, self.nas, self.work = tmp, tmp / "nas", tmp / "work"
        self.nas.mkdir()
        (tmp / "trajectory.json").write_text(json.dumps(traj, ensure_ascii=False), encoding="utf-8")
        if sent is not None:
            (tmp / "sent.json").write_text(json.dumps(sent, ensure_ascii=False), encoding="utf-8")
        self.patches = [mock.patch.object(gsdb_rk, "TRAJECTORY", str(tmp / "trajectory.json")),
                        mock.patch.object(rki, "NAS_RO", self.nas),
                        mock.patch.object(rki, "SENT_TRIGGER", tmp / "sent.json"),
                        mock.patch.object(rki, "RUN_RECORD", tmp / "run.json"),
                        mock.patch.object(rki, "WORK_ROOT", self.work),
                        mock.patch.object(rki, "NAMING_CANDIDATES", (str(NAMING_PY),))]

    def save_status(self, data: dict, sid: str = SID, root: Path | None = None) -> Path:
        path = (root or self.work) / sid / "status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()


class InspectCase(unittest.TestCase):
    def env(self, traj: dict, sent=TRIGGER) -> Env:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return self.enterContext(Env(tmp, traj, sent))

    def run_case(self, sent=TRIGGER, tools=(), messages=(), **over) -> Env:
        """正常结束:最终回答与 status.json 是同一份状态(over 改字段)。"""
        env = self.env(trajectory(answer(**over), tools=tools, messages=messages), sent)
        env.save_status(status_dict(**over))
        return env
