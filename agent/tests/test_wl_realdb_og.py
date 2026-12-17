"""L2 真库集成(测试方案第 5 节):gaussdb-whitelist ↔ 协议 mock(连真库)↔ 本地 openGauss。R-01 … R-07。

需要一个本地 openGauss(5.0.3,与 1.7.0 冒烟同款)与有监控权限的账号(MONADMIN:读 dbe_perf),由环境变量给出:
    WL_REALDB_PORT=5447  WL_REALDB_PASSWORD_FILE=~/.config/…/pw  [WL_REALDB_HOST=127.0.0.1  WL_REALDB_USER=gaussdb]
没给、psycopg2 不可用或连不上时整组跳过(跳过原因写明,不假装通过)。
本测试会在库里建业务夹具(库 wl_appdb、模式 app、表 orders / customers、函数 calc_total;已存在就沿用)并起 4 个会话造出
空闲事务、锁等待、慢查询(全部回滚);mock 侧只执行白名单条目,R-07 按 1.7.0「没改库」同一口径(env/db/baseline_*.sql)核对。
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import wl_contract_fixture as fx  # noqa: E402

from common.grmp.placeholder import render  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock import wl_entries as we  # noqa: E402

psycopg2 = pytest.importorskip("psycopg2")

HOST = os.environ.get("WL_REALDB_HOST", "127.0.0.1")
PORT = os.environ.get("WL_REALDB_PORT", "")
USER = os.environ.get("WL_REALDB_USER", "gaussdb")
PW_FILE = os.environ.get("WL_REALDB_PASSWORD_FILE", "")
APPDB = "wl_appdb"
APP = "wlr-app"
BASELINE_SQL = fx.REPO / "eval" / "harbor" / "env" / "db"
REG = Registry()
ADHOC = [n for n in REG.names() if n.startswith("adhoc.")]
SITE = {e.id: e for e in we.load_group(fx.GROUPS / "site_samples.yaml")}

FIXTURE_SQL = [
    "CREATE SCHEMA IF NOT EXISTS app",
    "CREATE TABLE IF NOT EXISTS app.orders(id int PRIMARY KEY, cust_id int, amount numeric(12,2))",
    "CREATE INDEX IF NOT EXISTS orders_cust_idx ON app.orders(cust_id)",
    "CREATE TABLE IF NOT EXISTS app.customers(id int PRIMARY KEY, name text)",
    "INSERT INTO app.orders SELECT g, g % 100, g * 1.5 FROM generate_series(1, 5000) g "
    "WHERE NOT EXISTS (SELECT 1 FROM app.orders)",
    "INSERT INTO app.customers SELECT g, concat('c', g) FROM generate_series(1, 100) g "
    "WHERE NOT EXISTS (SELECT 1 FROM app.customers)",
    "CREATE OR REPLACE FUNCTION app.calc_total(c int) RETURNS numeric AS "
    "$$ SELECT sum(amount) FROM app.orders WHERE cust_id = c $$ LANGUAGE sql",
]


def _password() -> str:
    return pathlib.Path(PW_FILE).expanduser().read_text(encoding="utf-8").splitlines()[0].strip()


def _connect(db="postgres", app="wlr-check", autocommit=True):
    conn = psycopg2.connect(host=HOST, port=int(PORT), user=USER, password=_password(), dbname=db,
                            application_name=app, connect_timeout=5)
    conn.autocommit = autocommit
    return conn


def _exec(db, statements):
    """逐条执行(自动提交;psycopg2 2.9 起 `with conn` 会开事务,CREATE DATABASE 进不去,所以不用它)。"""
    conn = _connect(db)
    try:
        cur = conn.cursor()
        for sql in statements:
            cur.execute(sql)
    finally:
        conn.close()


def _query(db, sql, args=None):
    conn = _connect(db)
    try:
        cur = conn.cursor()
        cur.execute(sql, args)
        return cur.fetchall()
    finally:
        conn.close()


def _ready_or_skip():
    if not PORT or not PW_FILE:
        pytest.skip("没给 WL_REALDB_PORT / WL_REALDB_PASSWORD_FILE:本机没有可用的 openGauss 测试库,L2 真库测试跳过")
    try:
        _connect().close()
    except Exception as exc:  # noqa: BLE001  连不上的原因各式各样,都写进跳过原因
        pytest.skip("连不上本地 openGauss %s:%s(%s)" % (HOST, PORT, str(exc).splitlines()[0][:120]))


def _ensure_fixture():
    if not _query("postgres", "SELECT 1 FROM pg_database WHERE datname = %s", (APPDB,)):
        _exec("postgres", ["CREATE DATABASE %s" % APPDB])
    _exec(APPDB, FIXTURE_SQL + ["ANALYZE app.orders", "ANALYZE app.customers", "SELECT app.calc_total(5)"])


def _baseline():
    """1.7.0「没改库」同一口径:用户表的手工 ANALYZE / VACUUM 时间、用户对象清单(postgres 与业务库各一份)。"""
    out = {}
    for name in ("maint", "rels"):
        sql = (BASELINE_SQL / ("baseline_%s.sql" % name)).read_text(encoding="utf-8")
        for db in ("postgres", APPDB):
            out[(name, db)] = sorted(tuple("" if c is None else str(c) for c in r) for r in _query(db, sql))
    return out


class Sessions:
    """造现场:空闲事务、持锁 + 等锁、慢查询(都在 wlr-app / wlr-slow 名下,结束时全部回滚)。"""

    def __init__(self):
        self.conns, self.threads = [], []

    def _open(self, app):
        conn = _connect(APPDB, app, autocommit=False)
        self.conns.append(conn)
        return conn

    def _bg(self, conn, sql):
        def run():
            try:
                conn.cursor().execute(sql)
            except Exception:  # noqa: BLE001  结束时被取消 / 回滚是预期的
                pass
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.threads.append(t)

    def start(self):
        idle = self._open(APP)
        idle.cursor().execute("SELECT 1 FROM app.orders LIMIT 1")             # 事务里空闲
        holder = self._open(APP)
        holder.cursor().execute("UPDATE app.orders SET amount = amount WHERE id = 1")
        self._bg(self._open(APP), "UPDATE app.orders SET amount = amount WHERE id = 1")   # 等锁
        self._bg(self._open("wlr-slow"), "SELECT pg_sleep(120)")
        time.sleep(2)
        return self

    def stop(self):
        for conn in self.conns:
            try:
                conn.cancel()
                conn.rollback()
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        for t in self.threads:
            t.join(timeout=10)


class RealMock(fx.ContractMock):
    """协议 mock 连真库(SQL 后端):实例 10.0.0.9 → 本地 openGauss 的 postgres 库,按 dbName 切到业务库。

    不开 --bank-like:数据库的原始报错(如对象不存在)回给调用方,R-05 要核对预检说明里的原因;多语句照样拒绝
    (--reject-multi-statement 默认开)。现场 GRMP 只回「agent诊断脚本执行失败」的形态由契约测试(C 组)覆盖。"""

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copy(fx.base_db(self.cache), self.store)
        mhome = self.root / "mock-home"
        mhome.mkdir(exist_ok=True)
        (mhome / "config.yaml").write_text(
            "connection_mode: gsql\nconnections:\n  - {name: og, type: gaussdb, host: %s, port: %s, database: postgres, "
            "user: %s, driver: psycopg2}\n" % (HOST, PORT, USER), encoding="utf-8")
        (self.root / "instances.yaml").write_text("%s: og\n" % fx.PRIMARY, encoding="utf-8")
        argv = [sys.executable, "-m", "grmp_middleware.grmp_mock", "--port", str(self.port), "--db", str(self.store),
                "--instances", str(self.root / "instances.yaml"), "--access-log", str(self.log),
                "--extra-dir", str(fx.GROUPS), "--extra-groups", ",".join(self.groups)] + list(self.flags)
        env = {**os.environ, "GRMP_AUTH_TOKEN": fx.TOKEN, fx.grmp_paths.PREFIX_ENV: fx.grmp_paths.EXAMPLE_PREFIX,
               "GSDB_HOME": str(mhome), "GSDB_PASSWORD": _password(), "PGAPPNAME": "grmp_mock"}
        with self.err_file.open("wb") as err:
            self.proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=err, cwd=str(fx.AGENT))
        fx.wait_port(self.port, self.proc, self.err_file)
        self.home.mkdir(parents=True, exist_ok=True)
        return self


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    _ready_or_skip()
    _ensure_fixture()
    before = _baseline()
    sessions = Sessions().start()
    m = RealMock(tmp_path_factory.mktemp("wlreal"), tmp_path_factory.mktemp("wlreal-cache"),
                 groups=("site_samples", "tripwires", "adhoc_pack")).start()
    try:
        yield m, before
    finally:
        m.stop()
        sessions.stop()


def _run(m, *args):
    return m.wl("run", *args, route_db=APPDB)


def _rows(out):
    return [dict(zip(out["columns"], r)) for r in out["rows"]]


# ---------------------------------------------------------------- R-01

@pytest.mark.parametrize("name", ADHOC)
def test_r01_every_adhoc_entry_runs_on_the_real_db(env, name):
    m, _before = env
    rec = REG.find(name)
    sid = next(e.id for e in we.load_group(fx.GROUPS / "adhoc_pack.yaml") if e.name == name)
    args = ["--id", sid]
    keys = {p.key for p in rec.params}
    if "limit" in keys:
        args += ["--param", "limit=20"]
    if "begin_time" in keys:
        args += ["--param", "begin_time=%s" % _ago(3600), "--param", "end_time=%s" % _ago(0)]
    code, out, raw, err = _run(m, *args)
    assert code == 0, raw + err
    cols = [c.strip().split()[-1].strip('"') for c in _select_list(rec.script_content)]
    assert out["columns"] == cols
    assert all(isinstance(v, str) for r in out["rows"] for v in r)          # 结果全是字符串


def _ago(seconds):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - seconds))


def _select_list(sql):
    body = re.split(r"\bFROM\b", re.split(r"\bSELECT\b", sql, maxsplit=1, flags=re.I)[1], maxsplit=1, flags=re.I)[0]
    depth, cur, out = 0, "", []
    for ch in body:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


# ---------------------------------------------------------------- R-02

def test_r02_local_regrouping_matches_the_db(env):
    m, _before = env
    code, out, raw, err = _run(m, "--id", "8001", "--param", "limit=1000", "--local-sql",
                               "SELECT state, count(*) AS n FROM t WHERE application_name = '%s' "
                               "GROUP BY state ORDER BY state" % APP)
    assert code == 0, raw + err
    direct = _query("postgres", "SELECT state, count(*) FROM pg_stat_activity WHERE application_name = %s "
                                "GROUP BY state ORDER BY state", (APP,))
    assert [(r["state"], int(r["n"])) for r in _rows(out)] == [(s, int(n)) for s, n in direct]
    assert ("idle in transaction", 2) in [(s, int(n)) for s, n in direct]    # 空闲事务 + 持锁后空闲的那条


# ---------------------------------------------------------------- R-03

def test_r03_superset_entry_filtered_locally_matches_the_db(env):
    m, _before = env
    code, out, raw, err = _run(m, "--id", "603", "--local-sql",
                               "SELECT relname, heap_blks_read, heap_blks_hit FROM t WHERE relname = 'customers'")
    assert code == 0, raw + err
    direct = _query(APPDB, "SELECT relname, heap_blks_read, heap_blks_hit FROM pg_statio_user_tables "
                           "WHERE relname = 'customers'")
    assert [(r["relname"], int(r["heap_blks_read"]), int(r["heap_blks_hit"])) for r in _rows(out)] == [
        (a, int(b), int(c)) for a, b, c in direct]


# ---------------------------------------------------------------- R-04

def test_r04_datetime_without_seconds_is_completed(env):
    m, _before = env
    before = len(m.calls())
    code, _out, raw, err = _run(m, "--id", "602", "--param", "begin_time=2026-12-16 10:00",
                                "--param", "end_time=2026-12-16 11:00")
    assert code == 0, raw + err
    sent = {p["param_name"]: p["param_value"] for p in m.calls()[before]["params_raw"]}
    assert sent == {"begin_time": "2026-12-16 10:00:00", "end_time": "2026-12-16 11:00:00"}


# ---------------------------------------------------------------- R-05

def test_r05_precheck_passes_good_sql_and_explains_a_missing_view(env):
    """白名单里没有能覆盖的(账号级连接上限):正确的 SQL 预检通过;视图名写错的预检不过并给出对象不存在的原因。"""
    m, _before = env
    common = ["--purpose", "看业务账号的连接数上限与有效期", "--gap", "现有技能看不到账号属性里的连接数上限",
              "--decides", "rolconnlimit 不为 -1 且等于报错时的连接数时,判为账号级上限所致",
              "--impact", "能区分库级上限与账号级上限,确定该找谁调整", "--param", "role_name:String:账号名:gaussdb"]
    sql = "SELECT rolname, rolconnlimit, rolvaliduntil FROM %s WHERE rolname = '{{role_name}}' LIMIT 100"
    code, good, raw, err = m.wl("propose", "--sql", sql % "pg_roles", *common, route_db=APPDB)
    assert code == 0 and good["precheck"]["status"] == "passed", raw + err
    code, bad, raw, err = m.wl("propose", "--sql", sql % "pg_rolez", *common, route_db=APPDB)
    assert bad is not None and (bad.get("precheck") or {}).get("status") == "failed", raw + err
    assert "does not exist" in bad["precheck"]["detail"] or "不存在" in bad["precheck"]["detail"]


# ---------------------------------------------------------------- R-06

def test_r06_string_param_is_substituted_as_plain_text(env):
    m, _before = env
    body = SITE["601"].record
    sql = render(body.script_content, body.params, {"db_name": "postgres"}, Settings())
    assert "datname = 'postgres'" in sql                                      # 引号是作者写的,mock 不加引号、不转义
    code, out, raw, err = _run(m, "--id", "601", "--param", "db_name=postgres")
    assert code == 0, raw + err
    direct = _query("postgres", "SELECT datname, confl_lock, confl_snapshot FROM pg_stat_database_conflicts "
                                "WHERE datname = 'postgres'")
    assert [(r["datname"], r["confl_lock"], r["confl_snapshot"]) for r in _rows(out)] == [
        (a, str(b), str(c)) for a, b, c in direct]


# ---------------------------------------------------------------- R-07(放最后:前面用例都跑过之后核对)

def test_r07_zz_database_unchanged_after_all_cases(env):
    m, before = env
    assert m.calls() and not [c for c in m.calls() if c.get("tripwire")]
    assert _baseline() == before
