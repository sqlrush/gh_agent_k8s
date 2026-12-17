"""宽口径条目包(registry/adhoc/,v1.7.1)与评测入口的白名单取数开关。

钉住:名字与 IMPL-SPEC 第 5 节一致、都带 dynamic: true、只读、limit 为 INTEGER、时间窗条目带 begin_time / end_time(DateTime)、
业务库条目登记了切库;额外条目组 adhoc_pack 由登记目录生成且是最新的;mock / 回放入口把 EVAL_WL_EXTRA / EVAL_WL_CMD /
EVAL_WL_DROP 传给 mock;compose 把额外条目组挂进 api 题的 mock、给回放题透传 GSDB_WL_MODE。
"""
import pathlib
import subprocess
import sys

import pytest
import yaml

AGENT = pathlib.Path(__file__).resolve().parents[1]
REPO = AGENT.parent
sys.path.insert(0, str(AGENT))

from common.grmp import routing  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.statement import is_read_only  # noqa: E402
from grmp_middleware.grmp_mock import wl_entries as we  # noqa: E402

ADHOC_DIR = AGENT / "scripts" / "registry" / "adhoc"
NAMES = ("adhoc.activity adhoc.locks adhoc.thread_wait adhoc.replication adhoc.repl_slots adhoc.db_conflicts "
         "adhoc.database adhoc.bgwriter adhoc.settings adhoc.prepared_xacts adhoc.user_tables adhoc.user_indexes "
         "adhoc.statio_tables adhoc.xact_tables adhoc.user_functions adhoc.table_sizes adhoc.session_memory "
         "adhoc.wlm_sessions adhoc.asp_window adhoc.stmt_history_window").split()
BUSINESS = {"adhoc.user_tables", "adhoc.user_indexes", "adhoc.statio_tables", "adhoc.xact_tables",
            "adhoc.user_functions", "adhoc.table_sizes"}
WINDOWED = {"adhoc.asp_window", "adhoc.stmt_history_window"}
NO_LIMIT = {"adhoc.replication", "adhoc.repl_slots", "adhoc.db_conflicts", "adhoc.database", "adhoc.bgwriter",
            "adhoc.settings", "adhoc.prepared_xacts"}
HARBOR = REPO / "eval" / "harbor"
REG = Registry()


def test_names_are_exactly_the_agreed_twenty():
    assert sorted(n for n in REG.names() if n.startswith("adhoc.")) == sorted(NAMES)
    assert sorted("adhoc.%s" % p.stem for p in ADHOC_DIR.glob("*.yaml")) == sorted(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_each_entry_is_dynamic_readonly_and_well_parameterised(name):
    raw = yaml.safe_load((ADHOC_DIR / ("%s.yaml" % name.split(".", 1)[1])).read_text(encoding="utf-8"))
    rec = REG.find(name)
    assert raw.get("dynamic") is True and rec.readonly and is_read_only(rec.script_content)
    types = {p.key: p.type for p in rec.params}
    if name in NO_LIMIT:
        assert types == {}
    else:
        assert types.get("limit") == "INTEGER"
    if name in WINDOWED:
        assert types.get("begin_time") == types.get("end_time") == "DATETIME"
        assert rec.database_type == routing.POSTGRES                     # gs_asp / statement_history 只在 postgres 库
    assert (rec.database_type == routing.APPBUSINESS) == (name in BUSINESS)
    assert routing.is_business(name) == (name in BUSINESS)


def test_adhoc_pack_is_generated_from_the_registry_and_up_to_date():
    res = subprocess.run([sys.executable, str(HARBOR / "env" / "grmp" / "gen_adhoc_pack.py"), "--check"],
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    pack = we.load_group(HARBOR / "scenarios" / "_base" / "whitelist" / "adhoc_pack.yaml")
    for e in pack:
        want = REG.find(e.name)
        assert (e.record.script_content, e.record.parameter_config, e.record.database_type) == (
            want.script_content, want.parameter_config, want.database_type), e.name


def test_adhoc_pack_matches_the_delivered_delta_when_present():
    """交付的 1.7.1 增量登记语句(wl-integrate 导出)里的 adhoc.* 与额外条目组逐字一致;增量文件还没导出时跳过。"""
    from grmp_middleware.grmp_mock import dml_import

    texts = [f.read_text(encoding="utf-8") for f in sorted((REPO / "docs" / "delivery").glob("scripts-delta-*.sql"))]
    rows = [r for t in texts if "'adhoc." in t and "INSERT INTO" in t for r in dml_import.parse(t)
            if str(r["script_name"]).startswith("adhoc.")]
    if not rows:
        pytest.skip("还没有含 adhoc.* 的增量登记语句(docs/delivery/scripts-delta-*.sql)")
    pack = {e.name: e.record for e in we.load_group(HARBOR / "scenarios" / "_base" / "whitelist" / "adhoc_pack.yaml")}
    for r in rows:
        rec = pack[r["script_name"]]
        assert (r["script_content"], r["parameter_config"], r["database_type"]) == (
            rec.script_content, rec.parameter_config, rec.database_type), r["script_name"]


@pytest.mark.parametrize("script", ["mock-entry.sh", "replay-entry.sh"])
def test_entry_scripts_pass_the_whitelist_switches(script):
    path = HARBOR / "env" / "grmp" / script
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0
    text = path.read_text(encoding="utf-8")
    for needle in ("EVAL_WL_EXTRA", "--extra-groups", "EVAL_WL_CMD", "--list-cmd", "--drop", "--extra-dir"):
        assert needle in text, needle


def test_compose_mounts_groups_and_passes_the_mode():
    services = yaml.safe_load((HARBOR / "env" / "compose" / "services.yaml").read_text(encoding="utf-8"))["services"]
    assert "../../scenarios/_base/whitelist:/wl-extra:ro" in services["grmp"]["volumes"]
    env = services["main-replay"]["environment"]
    assert (env["GSDB_WL_MODE"], env["GSDB_WL_BUDGET"], env["GSDB_WL_PROPOSAL_DISPLAY"], env["GSDB_WL_PROPOSAL_DML"]) == (
        "${GSDB_WL_MODE:-full}", "${GSDB_WL_BUDGET:-3,4,2}", "${GSDB_WL_PROPOSAL_DISPLAY:-answer}",
        "${GSDB_WL_PROPOSAL_DML:-answer}")
    assert "../../scenarios/_base:/scenario-base:ro" in services["grmp-replay"]["volumes"]


def test_drop_parsing_in_the_entry_scripts_keeps_patterns_verbatim(tmp_path):
    """EVAL_WL_DROP 按逗号拆、去首尾空白,通配符原样交给 mock(不被 shell 展开)。"""
    text = (HARBOR / "env" / "grmp" / "replay-entry.sh").read_text(encoding="utf-8")
    start = text.index("IFS=',' read -r -a DROPS")
    end = text.index("done", start) + len("done")
    (tmp_path / "health.xact_x").write_text("", encoding="utf-8")         # 有同名文件也不能被通配展开
    script = "set -euo pipefail\nWL_FLAGS=()\n%s\nprintf '%%s\\n' \"${WL_FLAGS[@]}\"\n" % text[start:end]
    out = subprocess.run(["bash", "-c", script], cwd=str(tmp_path), capture_output=True, text=True,
                         env={"EVAL_WL_DROP": " 601 , adhoc.db_conflicts,health.xact*", "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.split("\n")[:6] == ["--drop", "601", "--drop", "adhoc.db_conflicts", "--drop", "health.xact*"]


def test_replay_wl_records_extra_groups_and_list_cmd_only_when_given(tmp_path):
    import importlib.util
    import json
    import sqlite3

    spec = importlib.util.spec_from_file_location("_replay_wl_wlmock", HARBOR / "env" / "grmp" / "replay_wl.py")
    rw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rw)
    db = tmp_path / "wl.db"
    with sqlite3.connect(str(db)) as con:
        con.execute("create table script_config (id text, script_name text, is_valid integer)")
        con.execute("create table script_local (script_name text primary key, readonly integer not null)")
        con.execute("insert into script_config values ('1', 'adhoc.locks', 1)")
    assert rw.main([str(db), str(tmp_path / "a.json"), "v1.7.1", "adhoc.*", "site_samples, tripwires", "omit"]) == 0
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == {
        "wl": "v1.7.1", "writable": [], "dropped": ["adhoc.locks"], "extra": ["site_samples", "tripwires"],
        "list_cmd": "omit"}
    assert rw.main([str(db), str(tmp_path / "b.json"), "v1.7.1", "", "", ""]) == 0
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8")) == {"wl": "v1.7.1", "writable": [], "dropped": []}
    assert rw.main([str(db)]) == 2
