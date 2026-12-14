#!/usr/bin/env python3
"""REP-4 校准:在 T+10s 跑白名单脚本,汇总两晚窗口的数字。用法: python3 calib.py <agent 根目录> <场景目录> [脚本名 ...]"""
import datetime as dt
import json
import pathlib
import sys

AGENT = pathlib.Path(sys.argv[1])
SCEN = pathlib.Path(sys.argv[2])
ONLY = set(sys.argv[3:])
BASE = pathlib.Path(__file__).resolve().parents[3] / '_base'   # scenarios/_parked/REP-4/tools → scenarios/_base
sys.path.insert(0, str(AGENT))

from grmp_middleware.grmp_mock.replay import run as R  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=8))
T = dt.datetime(2026, 12, 7, 9, 30, 0, tzinfo=TZ)
be = R.make_backend(SCEN, BASE, 10.0, anchor=T.timestamp())
reg = R.Registry()


def run(name, **params):
    res = R.run_one(be, name, {k: str(v) for k, v in params.items()}, "db-primary", "coredb", reg)
    return res


def rows(res):
    data = res.get("data") if isinstance(res, dict) else None
    if isinstance(data, dict) and "rows" in data:
        return data["rows"]
    return data if isinstance(data, list) else res


def show(title, res, limit=40):
    if ONLY and title.split()[0] not in ONLY:
        return
    print("==", title)
    r = rows(res)
    if isinstance(r, list):
        for x in r[:limit]:
            print("  ", json.dumps(x, ensure_ascii=False, default=str))
        if len(r) > limit:
            print("   ... %d rows" % len(r))
    else:
        print(json.dumps(r, ensure_ascii=False, default=str)[:3000])


for b, e in ((9096, 9097), (9120, 9121)):
    show("waitevent.instance_time %d-%d" % (b, e), run("waitevent.instance_time", b=b, e=e))
    show("waitevent.events %d-%d" % (b, e), run("waitevent.events", b=b, e=e, top=20))
    show("wdr.top_sql %d-%d" % (b, e), run("wdr.top_sql", b=b, e=e, top=15))
    show("wdr.redo_io %d-%d" % (b, e), run("wdr.redo_io", b=b, e=e))
    show("wdr.waits %d-%d" % (b, e), run("wdr.waits", b=b, e=e, top=20))
show("wdr.snapshots", run("wdr.snapshots", limit=30), 8)
show("env.wdr_load_series", run("env.wdr_load_series", begin_snap=9094, end_snap=9123), 40)
show("lockwait.hist_pairs", run("lockwait.hist_pairs", begin_time="2026-12-07 01:00:00", end_time="2026-12-07 01:35:00", limit=200), 60)
show("lockwait.hist_sessions", run("lockwait.hist_sessions", begin_time="2026-12-07 01:00:00", end_time="2026-12-07 01:35:00", limit=200), 60)
show("lockwait.hist_status", run("lockwait.hist_status", begin_time="2026-12-07 01:00:00", end_time="2026-12-07 01:35:00"), 60)
show("health.sync_commit", run("health.sync_commit"))
show("health.replication", run("health.replication"))
show("slowsql.slow_sql", run("slowsql.slow_sql", threshold_ms=1000, begin_time="2026-12-07 00:30:00", limit=50), 50)
show("diag.asp_app_series", run("diag.asp_app_series", begin_time="2026-12-07 00:50:00", end_time="2026-12-07 01:45:00",
                                datname="coredb", limit=200), 200)
