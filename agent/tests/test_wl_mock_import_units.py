"""登记语句导入(grmp_register --import-dml 与世界文件 whitelist.preload_ext,v1.7.1)。

口径:与 docs/delivery/scripts.sql 同一形态的 INSERT(白名单申请生成的 ext.* 也是这个形态)能原样导进 mock 白名单库,
读回的类型、正文、参数定义、执行库与登记语句逐字一致;名字已存在、id 撞车、写法不对时一条不导。
"""
import pathlib
import subprocess
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from common.grmp.script import ScriptRecord  # noqa: E402
from grmp_middleware.grmp_mock import __main__ as mock_main  # noqa: E402
from grmp_middleware.grmp_mock import dml, dml_import, wl_catalog as wc, wl_setup  # noqa: E402
from grmp_middleware.grmp_mock.store import ScriptStore  # noqa: E402

SCRIPTS_SQL = AGENT.parent / "docs" / "delivery" / "scripts.sql"
EXT = ("INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, "
       "region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, "
       "is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, \"extend\", compliance_mode, "
       "uuid) VALUES (grmp.script_config_seq.nextval, 'SQL', '%s', 'postgres', 1, 'ALL', NULL, NULL, NULL, "
       "'centralization', 'SELECT datname, confl_snapshot FROM pg_stat_database_conflicts WHERE datname = ''{{db_name}}''',"
       " '[{\"key\":\"db_name\",\"value\":\"\",\"type\":\"STRING\",\"autoAcquire\":false}]', 'AGENT', 1, '<工号>', now(), "
       "'<工号>', NULL, 0, NULL, 'ALL', uuid());")


def _store(tmp_path):
    store = ScriptStore(tmp_path / "wl.db")
    store.register(ScriptRecord(script_name="health.bgwriter", script_content="SELECT 1 AS x"))
    return store


def test_parse_reads_the_delivery_format_and_restores_quotes():
    rows = dml_import.parse(EXT % "ext.pg_stat_database_conflicts_1a2b3c")
    assert len(rows) == 1
    row = rows[0]
    assert row["script_content"] == "SELECT datname, confl_snapshot FROM pg_stat_database_conflicts WHERE datname = '{{db_name}}'"
    assert row["id"] == ("@", "nextval") and row["create_time"] == ("@", "now") and row["last_modify_time"] is None


def test_import_assigns_the_next_id_and_reads_back_verbatim(tmp_path):
    store = _store(tmp_path)
    names = dml_import.import_into(store, EXT % "ext.a_111111" + "\n" + EXT % "ext.b_222222", when="2026-12-16 10:00:00")
    assert names == ["ext.a_111111", "ext.b_222222"]
    a, b = store.find_by_name("ext.a_111111"), store.find_by_name("ext.b_222222")
    assert (a.id, b.id) == ("2", "3") and a.readonly and a.create_time == "2026-12-16 10:00:00"
    assert [p.key for p in a.params] == ["db_name"] and a.parameter_config == dml_import.parse(EXT % "x")[0]["parameter_config"]


@pytest.mark.parametrize("text, fragment", [
    (EXT % "health.bgwriter", "已存在"),
    (EXT % "ext.a_1" + EXT % "ext.a_1", "已存在"),
    ((EXT % "ext.c_3").replace("grmp.script_config_seq.nextval", "'1'"), "已被占用"),
    ((EXT % "ext.d_4").replace("now()", "sysdate"), "不认识"),
    ((EXT % "ext.e_5").replace(", uuid)", ", uuid, extra_col)").replace("uuid());", "uuid(), 1);"), "多 ['extra_col']"),
    ("SELECT 1;", "没有解析出"),
    ((EXT % "ext.f_6")[:-40], "没有闭合"),
])
def test_bad_or_conflicting_statements_import_nothing(tmp_path, text, fragment):
    store = _store(tmp_path)
    with pytest.raises(dml_import.DmlImportError, match=fragment.replace("[", r"\[").replace("]", r"\]")):
        dml_import.import_into(store, text)
    assert [r.script_name for r in store.list_all_including_invalid()] == ["health.bgwriter"]


def test_the_shipped_delivery_dml_imports_and_matches_the_registry(tmp_path):
    """docs/delivery/scripts.sql 能整份导入,读回与登记目录逐字一致(与 wl_import 同一口径)。"""
    store = ScriptStore(tmp_path / "wl.db")
    names = dml_import.import_into(store, SCRIPTS_SQL.read_text(encoding="utf-8"))
    reg = Registry()
    known = set(reg.names())
    checked = 0
    for name in names:
        if name not in known:
            continue
        got, want = store.find_by_name(name), reg.find(name)
        assert (got.script_type, got.script_content, got.parameter_config, got.database_type) == (
            want.script_type, want.script_content, want.parameter_config, want.database_type), name
        checked += 1
    assert checked >= 150


def test_mock_dml_export_round_trips(tmp_path):
    rec = Registry().find("health.bgwriter").with_id("7").stamped("u", "2026-12-16 10:00:00.000")
    store = ScriptStore(tmp_path / "wl.db")
    dml_import.import_into(store, dml.script_file([rec]))
    got = store.find_by_name("health.bgwriter")
    assert (got.id, got.script_content, got.parameter_config) == ("7", rec.script_content, rec.parameter_config)


def test_register_cli_imports_and_refuses_duplicates(tmp_path):
    _store(tmp_path)
    f = tmp_path / "ext.sql"
    f.write_text(EXT % "ext.cli_333333", encoding="utf-8")
    cmd = [sys.executable, "-m", "grmp_middleware.grmp_register", "--import-dml", str(f), "--db", str(tmp_path / "wl.db")]
    ok = subprocess.run(cmd, cwd=str(AGENT), capture_output=True, text=True, timeout=120)
    assert ok.returncode == 0 and "ext.cli_333333" in ok.stdout, ok.stderr
    again = subprocess.run(cmd, cwd=str(AGENT), capture_output=True, text=True, timeout=120)
    assert again.returncode == 1 and "已存在" in again.stderr


def test_register_main_is_untouched_by_the_import_switch():
    from grmp_middleware import grmp_register as gr
    assert gr.wants_import_dml(["--import-dml", "x.sql"]) and gr.wants_import_dml(["--import-dml=x.sql"])
    assert not gr.wants_import_dml(["--dml-out", "x.sql"])


def test_preload_ext_is_loaded_in_memory_after_the_largest_id(tmp_path):
    store = _store(tmp_path)
    world = tmp_path / "scene"
    (world / "preload").mkdir(parents=True)
    (world / "preload" / "ext.sql").write_text(EXT % "ext.pre_444444", encoding="utf-8")
    groups = AGENT.parent / "eval" / "harbor" / "scenarios" / "_base" / "whitelist"
    args = mock_main.build_parser().parse_args(["--extra-dir", str(groups), "--extra-groups", "tripwires"])
    wl = wc.Whitelist(store, wl_setup.build(args, store, {"preload_ext": ["preload/ext.sql"]}, world))
    entry = next(e for e in wl.entries() if e.name == "ext.pre_444444")
    assert (entry.id, entry.origin) == ("9010", "ext")
    assert store.find_by_name("ext.pre_444444") is None                     # 不改库文件
    with pytest.raises(ValueError, match="预导入"):
        wl_setup.build(args, store, {"preload_ext": ["preload/missing.sql"]}, world)
