#!/usr/bin/env python3
"""录 GRMP 回放 mock 的列结构基线:逐条执行白名单脚本,记下列名、列序、列类型与取值格式。

**只当列结构参照,不当数据用。** 数据来自一次性 openGauss 上临时造的负载,没有业务含义。

每条脚本写一份 ``<脚本名>.json``::

    {script, database_type, params_used, columns: [{name, type_oid, type_name, py_type}],
     sample_rows: [{列: render_cell 渲染后的字符串}](最多 3 行), row_count, error}

另写 ``_summary.md``(见 bl_summary.py)。执行路径与 grmp_mock/executor.py 一致:placeholder.render 文本替换 →
按 database_type 选库(appbusiness → 业务库,其余 → postgres)→ 只读会话 + 60 秒语句超时 → 取结果;
单元格用 serialize.render_cell(Settings 默认值)渲染。整套流程由同目录的 run.sh 起容器后调用:

    bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh            # 全部重录
    bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh --only wdr.top_sql,lockwait.pairs
    bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh --dump-full config.settings=_pg_settings_full.json

口令只从环境变量 RB_DB_PASSWORD 读,不打印、不落盘。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

HERE = pathlib.Path(__file__).resolve().parent
AGENT_ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(AGENT_ROOT))

import bl_params  # noqa: E402
import bl_scenario as scn  # noqa: E402
import bl_summary  # noqa: E402
from common.backends.base import DBError  # noqa: E402
from common.backends.psycopg2_backend import Psycopg2Backend, _format_pg_error  # noqa: E402
from common.grmp import routing, serialize  # noqa: E402
from common.grmp.placeholder import ParamError, render  # noqa: E402
from common.grmp.script import ScriptRecord  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware import grmp_register  # noqa: E402
from grmp_middleware.grmp_mock.executor import DEFAULT_STATEMENT_TIMEOUT_SECONDS  # noqa: E402

PASSWORD_ENV = "RB_DB_PASSWORD"
SAMPLE_ROWS = 3
MAX_CELL_CHARS = 4000          # generate_wdr_report 一格就是整份 HTML,样例里截断,标明原长
REGISTRY = AGENT_ROOT / "scripts" / "registry"


def load_scripts(include_unused: bool, only: Sequence[str]) -> List[ScriptRecord]:
    """登记进白名单的脚本 = registry 全部减去「没有任何 skill 调用」的(与 grmp_register --exclude-unused 同一判据)。"""
    records, errors = grmp_register.load_all(grmp_register.discover(REGISTRY))
    if errors:
        raise SystemExit("脚本定义校验失败:\n  " + "\n  ".join(errors))
    unused = set() if include_unused else set(grmp_register.scripts_no_skill_calls(REGISTRY))
    picked = [r for r in records if r.script_name not in unused]
    if only:
        unknown = sorted(set(only) - {r.script_name for r in picked})
        if unknown:
            raise SystemExit("--only 里这些不是登记的脚本:%s" % ", ".join(unknown))
        picked = [r for r in picked if r.script_name in set(only)]
    return sorted(picked, key=lambda r: r.script_name)


def open_backend(cfg: scn.DbCfg, dbname: str, read_only: bool) -> Psycopg2Backend:
    conn = SimpleNamespace(name="replay-baseline", host=cfg.host, port=cfg.port, database=dbname,
                           user=cfg.user, sslmode="disable")
    return Psycopg2Backend.open(conn, cfg.password, read_only=read_only)


def type_names(cfg: scn.DbCfg, dbname: str) -> Dict[int, str]:
    backend = open_backend(cfg, dbname, read_only=True)
    try:
        _cols, rows = backend.query("SELECT oid::bigint, typname::text FROM pg_type")
    finally:
        backend.close()
    return {int(oid): name for oid, name in rows}


def _py_type(rows: Sequence[Sequence[Any]], idx: int) -> Optional[str]:
    seen: List[str] = []
    for row in rows:
        if row[idx] is not None and type(row[idx]).__name__ not in seen:
            seen.append(type(row[idx]).__name__)
    return "|".join(seen) if seen else None


def _cell(value: Any, settings: Settings) -> str:
    text = serialize.render_cell(value, settings)
    if len(text) > MAX_CELL_CHARS:
        return text[:MAX_CELL_CHARS] + "…[样例截断,原长 %d 字符]" % len(text)
    return text


def _target_db(rec: ScriptRecord) -> str:
    return scn.BIZ_DB if rec.database_type == routing.APPBUSINESS else scn.PG_DB


def run_sql(cfg: scn.DbCfg, rec: ScriptRecord, sql: str):
    """(description, rows)。连库与执行的报错原样上抛成 DBError。"""
    backend = open_backend(cfg, _target_db(rec), read_only=rec.readonly)
    try:
        backend.set_statement_timeout(DEFAULT_STATEMENT_TIMEOUT_SECONDS)
        cur = backend._raw.cursor()      # 要 cursor.description 里的 type_code,backend.query 只给列名
        try:
            cur.execute(sql)             # 不带参数:与后端一致,避免 psycopg2 做 %-插值
            desc = list(cur.description or [])
            rows = [tuple(r) for r in cur.fetchall()] if desc else []
        except Exception as exc:  # noqa: BLE001 —— 报错原文按后端同一形态记下
            raise DBError(_format_pg_error(exc)) from exc
        finally:
            cur.close()
    finally:
        backend.close()
    return desc, rows


def record_one(cfg: scn.DbCfg, rec: ScriptRecord, facts: Dict[str, str],
               typnames: Dict[str, Dict[int, str]], settings: Settings) -> Dict[str, Any]:
    values = bl_params.values_for(rec.script_name, [p.key for p in rec.params], facts)
    used = dict(values)
    if rec.database_type == routing.APPBUSINESS:
        used = {routing.PARAM: scn.BIZ_DB, **values}       # 接口二里调用方要带的路由参数
    out: Dict[str, Any] = {"script": rec.script_name, "database_type": rec.database_type,
                           "params_used": used, "columns": [], "sample_rows": [], "row_count": 0, "error": None}
    try:
        sql = render(rec.script_content, rec.params, values, settings)
        desc, rows = run_sql(cfg, rec, sql)
    except ParamError as exc:
        out["error"] = "ParamError: %s" % exc
        return out
    except DBError as exc:
        out["error"] = str(exc)
        return out
    names = typnames[_target_db(rec)]
    out["columns"] = [{"name": d[0], "type_oid": int(d[1]), "type_name": names.get(int(d[1])),
                       "py_type": _py_type(rows, i)} for i, d in enumerate(desc)]
    cols = [d[0] for d in desc]
    out["sample_rows"] = [{c: _cell(v, settings) for c, v in zip(cols, row)} for row in rows[:SAMPLE_ROWS]]
    out["row_count"] = len(rows)
    return out


def write_json(out_dir: pathlib.Path, result: Dict[str, Any]) -> None:
    path = out_dir / ("%s.json" % result["script"])
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare(cfg: scn.DbCfg, rounds: int) -> List[int]:
    """负载 → 快照 → 改参数 + 负载 → 快照 → 负载 → 快照:最近三个快照两两成段,当前段与基线段都有语句增量,
    首末快照之间配置有变化。"""
    snaps = []
    for i in range(3):
        if i == 1:
            scn.change_config(cfg)
        scn.run_workload(cfg, rounds)
        time.sleep(2)
        snaps.append(scn.take_snapshot(cfg))
    return snaps


def record_all(cfg: scn.DbCfg, scripts: List[ScriptRecord], out_dir: pathlib.Path,
               rounds: int, settle: int) -> Dict[str, str]:
    prepare(cfg, rounds)
    with scn.Background(cfg) as bg:
        scn.log("后台会话已起,等 %d 秒让 ASP 样本 / 语句历史落表" % settle)
        time.sleep(settle)
        scn.run_workload(cfg, 3)          # 刚结束的语句:资源监控的「历史」视图只留几分钟
        time.sleep(6)
        admin = scn.connect(cfg, scn.PG_DB, "rb-discover")
        try:
            facts = bl_params.discover(admin, bg.sessions(admin))
        finally:
            admin.close()
        facts["scenario_notes"] = "; ".join(bg.notes)
        scn.log("参数取值依据:%s" % {k: v for k, v in facts.items() if k != "db_version"})
        typnames = {db: type_names(cfg, db) for db in (scn.PG_DB, scn.BIZ_DB)}
        settings = Settings()
        for i, rec in enumerate(scripts, 1):
            result = record_one(cfg, rec, facts, typnames, settings)
            write_json(out_dir, result)
            state = "报错" if result["error"] else "%d 行" % result["row_count"]
            print("[%3d/%d] %-34s %s" % (i, len(scripts), rec.script_name, state), flush=True)
    return facts


def dump_full(cfg: scn.DbCfg, spec: str, out_dir: pathlib.Path) -> int:
    """--dump-full 脚本名=文件名:不造负载,只把这条脚本的全部行(render_cell 渲染后)写成 JSON 数组。
    给需要整张结果做底的投影器用(如 config.settings 的 758 行参数元数据)。顶层是数组、不带 script 键,
    不会被当成某条脚本的录像。只支持不依赖现查取值(快照号、pid 等)的脚本。"""
    name, _, fname = spec.partition("=")
    if not name or not fname or "/" in fname:
        print("--dump-full 要写成 脚本名=文件名(文件放在输出目录下)", file=sys.stderr)
        return 2
    rec = load_scripts(False, [name])[0]
    scn.change_config(cfg)            # 录像时首末快照之间改过这个参数,保持一致
    values = bl_params.values_for(rec.script_name, [p.key for p in rec.params], {})
    desc, rows = run_sql(cfg, rec, render(rec.script_content, rec.params, values, Settings()))
    cols = [d[0] for d in desc]
    data = [{c: _cell(v, Settings()) for c, v in zip(cols, row)} for row in rows]
    path = out_dir / fname
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    scn.log("已写 %s(%d 行 × %d 列)" % (path, len(data), len(cols)))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="录 GRMP 回放 mock 的列结构基线")
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=5432)
    ap.add_argument("--user", default="gaussdb")
    ap.add_argument("--out", default=str(HERE), help="JSON 与 _summary.md 的输出目录(默认本目录)")
    ap.add_argument("--only", default="", help="只重录这几条(逗号分隔);_summary.md 仍按目录里全部 JSON 汇总")
    ap.add_argument("--include-unused", action="store_true", help="连没有 skill 调用的 13 条一起录")
    ap.add_argument("--rounds", type=int, default=20, help="每段负载的轮数")
    ap.add_argument("--settle", type=int, default=25, help="起后台会话后等多少秒再录")
    ap.add_argument("--dump-full", default="", metavar="脚本名=文件名",
                    help="不录基线,只把这条脚本的全部行写成 JSON 数组(如 config.settings=_pg_settings_full.json)")
    args = ap.parse_args(argv)

    password = os.environ.get(PASSWORD_ENV, "")
    if not password:
        print("没设环境变量 %s(数据库口令)" % PASSWORD_ENV, file=sys.stderr)
        return 2
    cfg = scn.DbCfg(args.host, args.port, args.user, password)
    if args.dump_full:
        return dump_full(cfg, args.dump_full, pathlib.Path(args.out))
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    scripts = load_scripts(args.include_unused, only)
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    scn.log("待录 %d 条脚本 → %s" % (len(scripts), out_dir))

    facts = record_all(cfg, scripts, out_dir, args.rounds, args.settle)
    registered = [r.script_name for r in load_scripts(args.include_unused, [])]
    if not only:                      # 全量重录时清掉已不在白名单里的旧结果;_ 开头的(如 --dump-full 导出)不动
        for stale in out_dir.glob("*.json"):
            if not stale.name.startswith("_") and stale.stem not in registered:
                stale.unlink()
                scn.log("删除已不在白名单里的旧结果 %s" % stale.name)
    summary = bl_summary.build(out_dir, registered, facts)
    (out_dir / "_summary.md").write_text(summary, encoding="utf-8")
    scn.log("已写 %s" % (out_dir / "_summary.md"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
