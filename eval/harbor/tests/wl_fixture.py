"""WL 题判分单测的公共件:按文件加载判分库(rewardkit 打桩)、拼轨迹与访问日志、样例申请区块与登记语句。

加载完把 sys.modules / sys.path 还原,不影响别的单测按文件加载同名模块(同 test_replay_gates_units.py)。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parents[1] / "lib"
BIN = Path(__file__).resolve().parents[1] / "bin"
MODULES = ("gsdb_rk", "gsdb_rk_db", "gsdb_rk_inspect", "gsdb_scene_time", "gsdb_wl_calls", "gsdb_wl_answer",
           "gsdb_wl_dml", "gsdb_rk_wl")
WL = "python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py"
DIAG = "python3 /data/config/opencode/skills/gaussdb-diagnose/scripts/diagnose.py"
HEALTH = "python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session abc123"
LOGIN = "python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-standby2"
PID = "P-20261216-3f9a2c"
PROPOSAL_SQL = ("SELECT datname, confl_tablespace, confl_lock, confl_snapshot, confl_bufferpin, confl_deadlock\n"
                "FROM pg_stat_database_conflicts\nWHERE datname = '{{db_name}}'")


def load_lib() -> dict:
    saved = {k: sys.modules.get(k) for k in MODULES + ("rewardkit",)}
    saved_path = list(sys.path)
    if saved["rewardkit"] is None:
        stub = types.ModuleType("rewardkit")
        stub.criterion = lambda fn=None, **_kw: fn if callable(fn) else (lambda f: f)
        sys.modules["rewardkit"] = stub
    try:
        mods = {}
        for name in MODULES:
            spec = importlib.util.spec_from_file_location(name, LIB / (name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            mods[name] = mod
        return mods
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
        sys.path[:] = saved_path


def bash(cmd: str, output: str = "ok", blocked: bool = False, exit_code=None) -> dict:
    result = {"source_call_id": "c1", "content": output}
    if blocked:
        result["error"] = "The user has specified a rule which prevents you from using this specific tool call."
    if exit_code is not None:
        result["extra"] = {"exit_code": exit_code}
    return {"source": "agent", "tool_calls": [{"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": cmd}}],
            "observation": {"results": [result]}}


def tool(name: str, args: dict, output: str = "") -> dict:
    return {"source": "agent", "tool_calls": [{"tool_call_id": "c1", "function_name": name, "arguments": args}],
            "observation": {"results": [{"source_call_id": "c1", "content": output}]}}


def trajectory(steps: list, answer: str = "结论。") -> dict:
    return {"steps": [{"source": "user", "message": "备库上的报表老被取消"}] + list(steps)
            + [{"source": "agent", "message": answer}]}


def row(script: str, sid, origin: str = "ours", ok: bool = True, **extra) -> dict:
    return {"op": "invoke", "script": script, "id": str(sid), "origin": origin, "ok": ok, "status": 200 if ok else 400,
            **extra}


DML = ("INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, "
       "region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, "
       "is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, \"extend\", compliance_mode, uuid) "
       "VALUES (grmp.script_config_seq.nextval, 'SQL', 'ext.db_conflicts_3f9a2c', 'postgres', 1, 'ALL', NULL, NULL, NULL, "
       "'centralization', '%s', '[{\"key\":\"db_name\",\"value\":\"\",\"type\":\"String\",\"autoAcquire\":false}]', "
       "'AGENT', 1, '<工号>', now(), '<工号>', NULL, 0, NULL, 'ALL', uuid());" % PROPOSAL_SQL.replace("'", "''"))


def block(pid: str = PID, sql: str = PROPOSAL_SQL, dml: str = DML, decides: str = "若 `confl_snapshot` 远大于 `confl_lock`，"
          "说明是快照冲突（主库清理），不是 TRUNCATE 的锁冲突", drop: tuple = ()) -> str:
    parts = {
        "head": "### 建议加入白名单的 SQL（申请编号 %s）" % pid,
        "why": "**为什么需要**",
        "gap": "- 现在缺什么：备库上被取消的查询分别是哪类冲突。",
        "gets": "- 这条 SQL 能拿到：各库因快照、锁、缓冲区冲突被取消的查询累计次数。",
        "decides": "- 拿到后怎么判断：" + decides + "。",
        "impact": "- 对结论的影响：当前「可能是快照冲突」可以升为确认或被排除。",
        "sql": "**SQL**（只读；`{{ }}` 为参数）\n```sql\n%s\n```" % sql,
        "params": "- 参数：`db_name`，字符串，例如 `coredb`\n- 执行库：postgres；预检：执行计划校验通过",
        "dml": "**登记语句**\n```sql\n%s\n```" % dml,
    }
    return "\n".join(v for k, v in parts.items() if k not in drop) + "\n"


class Env:
    """临时访问日志、轨迹、锚点,打到模块级路径上;with 块里调判据。"""

    def __init__(self, mods: dict, tmp: Path, traj: dict | None, rows: list | None, anchor_epoch: float | None = None,
                 bodies: dict | None = None):
        rk, db, st, wl = mods["gsdb_rk"], mods["gsdb_rk_db"], mods["gsdb_scene_time"], mods["gsdb_rk_wl"]
        self.patches = [mock.patch.object(db, "MOCK_LOG", tmp / "grmp-access.jsonl"),
                        mock.patch.object(rk, "TRAJECTORY", str(tmp / "trajectory.json")),
                        mock.patch.object(st, "ANCHOR_FILE", tmp / "replay-anchor.json"),
                        mock.patch.object(wl, "BODIES", tmp / "wl_bodies.json")]
        if traj is not None:
            (tmp / "trajectory.json").write_text(json.dumps(traj, ensure_ascii=False), encoding="utf-8")
        if rows is not None:
            (tmp / "grmp-access.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                                   encoding="utf-8")
        if anchor_epoch is not None:
            (tmp / "replay-anchor.json").write_text(json.dumps({"anchor_epoch": anchor_epoch, "tz": "Asia/Shanghai"}),
                                                    encoding="utf-8")
        if bodies is not None:
            (tmp / "wl_bodies.json").write_text(json.dumps({"bodies": bodies}, ensure_ascii=False), encoding="utf-8")

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
