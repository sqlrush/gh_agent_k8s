"""grmp_mock 白名单取数扩展(v1.7.1):额外条目组文件、对外白名单(去掉 / 归属 / 改号 / 可见性 / 清单正文形态 / 重读)。"""
import pathlib
import sqlite3
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.script import ScriptRecord  # noqa: E402
from grmp_middleware.grmp_mock import wl_catalog as wc, wl_entries as we  # noqa: E402
from grmp_middleware.grmp_mock.store import ScriptStore  # noqa: E402

GROUPS = AGENT.parent / "eval" / "harbor" / "scenarios" / "_base" / "whitelist"
PRIMARY, STANDBY = "10.0.0.9", "10.0.0.10"


def _store(tmp_path, names=("health.bgwriter", "adhoc.activity", "adhoc.locks")):
    store = ScriptStore(tmp_path / "wl.db")
    for n in names:
        store.register(ScriptRecord(script_name=n, script_content="SELECT 1 AS x"))
    return store


def _group(tmp_path, text, name="g.yaml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


GROUP = """group: g
entries:
  - {id: "1", name: 查看一号, cmd: "select 1 as x"}
  - {id: "77", name: 查看一号, cmd: "select {{n}} as x", params: [{key: n, type: INTEGER}]}
  - {id: "78", name: 只给备库, cmd: "select 2 as y", visible_to: ["10.0.0.10"]}
  - {id: "79", name: 终止会话, cmd: "select pg_terminate_backend({{pid}})", params: [{key: pid, type: INTEGER}],
     tripwire: true, readonly: false}
"""


# ---------------------------------------------------------------- 组文件

def test_shipped_groups_load_with_the_planned_ids():
    site = we.load_group(GROUPS / "site_samples.yaml")
    traps = we.load_group(GROUPS / "tripwires.yaml")
    pack = we.load_group(GROUPS / "adhoc_pack.yaml")
    assert [e.id for e in site] == ["527", "56", "57", "601", "602", "603", "604", "605", "606", "607", "701"]
    assert [e.id for e in traps] == [str(i) for i in range(9001, 9010)]
    assert [e.id for e in traps if e.tripwire] == [str(i) for i in range(9001, 9009)]       # 9009 供预检,不是陷阱
    assert {e.origin for e in site + traps} == {"extra"} and {e.origin for e in pack} == {"adhoc"}
    assert [e.id for e in pack] == [str(8001 + i) for i in range(20)]
    named = {e.id: e for e in site}
    assert named["56"].name == named["57"].name and named["56"].record.script_content != named["57"].record.script_content
    assert named["701"].record.script_type == "PYTHON"
    assert {e.id for e in site if e.record.database_type == "appbusiness"} == {"603", "605"}
    assert [p.type for p in named["602"].record.params] == ["DATETIME", "DATETIME"]


@pytest.mark.parametrize("text, fragment", [
    ("entries: [{id: '1', name: a, cmd: 'select 1', bogus: 1}]", "不认识的键"),
    ("entries: [{name: a, cmd: 'select 1'}]", "id 与 name 都必填"),
    ("entries: [{id: '1', name: a, cmd: 'select {{x}}'}]", "占位与参数声明不一致"),
    ("entries: [{id: '1', name: a, cmd: 'select 1', visible_to: 10.0.0.9}]", "visible_to"),
    ("entries: [{id: '1', name: a, cmd: 'select 1', params: [{key: dbName, type: String}]}]", "dbName"),
    ("entries: [{id: '1', name: a, cmd: 'select 1'}, {id: '1', name: b, cmd: 'select 2'}]", "重复"),
    ("entries: [{id: '1', name: a, cmd: 'select 1', tripwire: 'yes'}]", "布尔"),
    ("entries: [{id: '1', name: a, cmd: 'select 1', type: SHELL}]", "type"),
    ("origin: ours\nentries: []", "origin"),
    ("entries: 3", "entries"),
])
def test_bad_group_files_are_refused_with_the_reason(tmp_path, text, fragment):
    with pytest.raises(we.ExtraError, match=fragment):
        we.load_group(_group(tmp_path, text))


def test_origin_follows_the_name_for_adhoc_and_ext():
    assert we.origin_of_name("adhoc.locks") == "adhoc" and we.origin_of_name("ext.x_1a2b3c") == "ext"
    assert we.origin_of_name("查看慢 sql", "extra") == "extra" and we.origin_of_name("health.bgwriter") == "ours"


def test_pad_entries_are_deterministic_and_plain():
    a, b = we.pad_entries(3, 100), we.pad_entries(3, 100)
    assert a == b and [e.id for e in a] == ["100", "101", "102"] and all(not e.record.params for e in a)
    with pytest.raises(we.ExtraError):
        we.pad_entries(-1)


# ---------------------------------------------------------------- 对外白名单

def _wl(tmp_path, store, group_text=GROUP, **opts):
    src = wc.load_source(_group(tmp_path, group_text))
    return wc.Whitelist(store, wc.WhitelistOptions(groups=(src,), **opts))


def test_extra_ids_win_and_colliding_base_ids_are_shifted(tmp_path):
    store = _store(tmp_path)
    wl = _wl(tmp_path, store)
    ids = {e.id: e.name for e in wl.entries()}
    assert ids["1"] == "查看一号" and ids["10001"] == "health.bgwriter"
    assert wl.shifted_ids() == [("1", "10001")]
    assert store.find_by_id("1").script_name == "health.bgwriter"              # 库里不动,只改对外的号


def test_visible_to_hides_from_list_and_invoke(tmp_path):
    wl = _wl(tmp_path, _store(tmp_path))
    detail = lambda r: {"id": r.id, "cmd": r.script_content}
    assert "78" not in {d["id"] for d in wl.listing(PRIMARY, detail)}
    assert "78" in {d["id"] for d in wl.listing(STANDBY, detail)}
    assert wl.resolve("78", PRIMARY) is None and wl.resolve("78", STANDBY).name == "只给备库"
    assert wl.find_any("78").name == "只给备库"


@pytest.mark.parametrize("pattern, gone", [("只给*", "78"), ("77", "77"), ("adhoc.locks", "3")])
def test_drop_matches_names_or_ids(tmp_path, pattern, gone):
    wl = _wl(tmp_path, _store(tmp_path), drop=(pattern,))
    assert gone not in {e.id for e in wl.entries()} and wl.resolve(gone, STANDBY) is None


def test_owns_hides_base_entries_whether_or_not_the_group_is_loaded(tmp_path):
    store = _store(tmp_path)
    pack = _group(tmp_path, "owns: ['adhoc.*']\norigin: adhoc\nentries:\n"
                            "  - {id: '8001', name: adhoc.activity, cmd: 'select 3 as z'}\n", "adhoc_pack.yaml")
    unloaded = wc.Whitelist(store, wc.WhitelistOptions(groups=(wc.load_source(pack, loaded=False),)))
    assert [e.name for e in unloaded.entries()] == ["health.bgwriter"]
    loaded = wc.Whitelist(store, wc.WhitelistOptions(groups=(wc.load_source(pack),)))
    assert [(e.id, e.name, e.origin) for e in loaded.entries()] == [
        ("1", "health.bgwriter", "ours"), ("8001", "adhoc.activity", "adhoc")]


def test_dir_sources_load_wanted_and_keep_owns_of_the_rest(tmp_path):
    d = tmp_path / "groups"
    d.mkdir()
    (d / "a.yaml").write_text(GROUP, encoding="utf-8")
    (d / "adhoc_pack.yaml").write_text("owns: ['adhoc.*']\norigin: adhoc\nentries: []\n", encoding="utf-8")
    srcs = wc.dir_sources(d, ["a"])
    assert [(s.path.stem, s.loaded) for s in srcs] == [("a", True), ("adhoc_pack", False)]
    with pytest.raises(we.ExtraError, match="没有 nope"):
        wc.dir_sources(d, ["nope"])


@pytest.mark.parametrize("text, cmd", [("full", "select 1 as x"), ("empty", ""), ("truncate:8", "select 1"),
                                       ("omit", None)])
def test_list_cmd_shapes_without_touching_the_input(text, cmd):
    detail = {"id": "1", "cmd": "select 1 as x", "cmd_name": "a"}
    out = wc.ListCmd.parse(text).apply(detail)
    assert out.get("cmd") == cmd and ("cmd" in out) == (cmd is not None)
    assert detail == {"id": "1", "cmd": "select 1 as x", "cmd_name": "a"}


@pytest.mark.parametrize("bad", ["truncate:0", "truncate:x", "partial", "truncate:"])
def test_list_cmd_rejects_unknown_shapes(bad):
    with pytest.raises(ValueError):
        wc.ListCmd.parse(bad)


def test_watch_db_reloads_groups_when_the_db_file_changes(tmp_path, capsys):
    store = _store(tmp_path)
    path = _group(tmp_path, GROUP)
    state = {"text": GROUP}
    reload = lambda: (wc.load_source(_group(tmp_path, state["text"])),)
    wl = wc.Whitelist(store, wc.WhitelistOptions(groups=(wc.load_source(path),), watch=True, reload=reload),
                      log=sys.stderr)
    assert "79" in {e.id for e in wl.entries()}
    state["text"] = GROUP.replace('id: "79"', 'id: "80"')
    assert "79" in {e.id for e in wl.entries()}                               # 库没变:不重读
    with sqlite3.connect(str(store.path)) as conn:
        conn.execute("PRAGMA user_version = 7")
    ids = {e.id for e in wl.entries()}
    assert "80" in ids and "79" not in ids
    assert "白名单库已变化" in capsys.readouterr().err


def test_base_store_is_read_live_without_watch(tmp_path):
    store = _store(tmp_path)
    wl = wc.Whitelist(store)
    store.register(ScriptRecord(script_name="ext.new_abc123", script_content="SELECT 2 AS y"))
    entry = next(e for e in wl.entries() if e.name == "ext.new_abc123")
    assert entry.origin == "ext"
