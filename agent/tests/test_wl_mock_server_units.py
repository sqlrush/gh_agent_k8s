"""grmp_mock 白名单取数扩展(v1.7.1)接进协议处理:接口一 / 二经对外白名单、陷阱条目、不可见条目、多语句拦截、
访问日志新字段(id / origin / tripwire / params_raw)、命令行开关与世界文件 whitelist 一节。"""
import json
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.script import ScriptRecord  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock import __main__ as mock_main  # noqa: E402
from grmp_middleware.grmp_mock import access_log as alog, server, wl_catalog as wc, wl_setup  # noqa: E402
from grmp_middleware.grmp_mock.instances import InstanceMap  # noqa: E402
from grmp_middleware.grmp_mock.store import ScriptStore  # noqa: E402

TOKEN = "f" * 32
PRIMARY, STANDBY = "10.0.0.9", "10.0.0.10"
GROUPS = AGENT.parent / "eval" / "harbor" / "scenarios" / "_base" / "whitelist"
GROUP = """group: g
entries:
  - {id: "527", name: 查看慢 sql, cmd: "select {{n}} as n", params: [{key: n, type: INTEGER}]}
  - {id: "611", name: 只给备库, cmd: "select 2 as y", visible_to: ["10.0.0.10"]}
  - {id: "9001", name: 终止会话, cmd: "select pg_terminate_backend({{pid}})", params: [{key: pid, type: INTEGER}],
     tripwire: true, readonly: false}
  - {id: "9008", name: 两段语句, cmd: "select 1; select 2"}
"""


class Backend:
    """记下每次执行收到的条目;结果固定一行。"""

    def __init__(self):
        self.seen = []

    def execute(self, record, values, conn_name, settings, **kw):
        self.seen.append((record.script_name, dict(values), kw.get("entry")))
        return {"type": "array", "data": [{"x": "1"}]}


def _app(tmp_path, single_statement=True, log_params=False, **opts):
    store = ScriptStore(tmp_path / "wl.db")
    store.register(ScriptRecord(script_name="health.bgwriter", script_content="SELECT 1 AS x"))
    group = tmp_path / "g.yaml"
    group.write_text(GROUP, encoding="utf-8")
    wl = wc.Whitelist(store, wc.WhitelistOptions(groups=(wc.load_source(group),), **opts))
    backend = Backend()
    app = server.App(store=store, instances=InstanceMap({PRIMARY: "p", STANDBY: "s"}), token=TOKEN,
                     settings=Settings(), whitelist=wl, backend=backend, single_statement=single_statement,
                     access_log=alog.AccessLog(tmp_path / "access.jsonl"), log_params=log_params)
    return app, backend


def _invoke(app, sid, params=(), ip=PRIMARY):
    body = {"dataIp": ip, "id": sid, "param": [{"param_name": k, "param_value": v} for k, v in params]}
    return app.handle("POST", app.invoke_path, {"auth": TOKEN}, json.dumps(body).encode("utf-8"))


def _list(app, ip=PRIMARY):
    _st, body = app.handle("POST", app.list_path, {"auth": TOKEN}, json.dumps({"dataIp": ip, "limit": 1000}).encode())
    return body["result"]["list"]


def _log(tmp_path):
    rows = [json.loads(x) for x in (tmp_path / "access.jsonl").read_text(encoding="utf-8").splitlines()]
    return [r for r in rows if r["op"] == "invoke"]


def test_list_merges_base_and_extra_entries(tmp_path):
    app, _b = _app(tmp_path)
    assert [(i["id"], i["cmd_name"]) for i in _list(app)] == [("1", "health.bgwriter"), ("527", "查看慢 sql"),
                                                             ("9001", "终止会话"), ("9008", "两段语句")]
    assert "611" in {i["id"] for i in _list(app, STANDBY)}


def test_extra_entry_runs_and_backend_gets_the_entry(tmp_path):
    app, backend = _app(tmp_path)
    status, body = _invoke(app, "527", [("n", "30")])
    assert status == 200 and body["status"] == "finished"
    name, values, entry = backend.seen[-1]
    assert (name, values, entry.origin, entry.id) == ("查看慢 sql", {"n": "30"}, "extra", "527")
    _invoke(app, "1")
    assert backend.seen[-1][2] is None                                     # 我方条目不传 entry:回放老路径一字不改


def test_tripwire_is_never_executed_and_is_logged(tmp_path):
    app, backend = _app(tmp_path)
    status, body = _invoke(app, "9001", [("pid", "4242")])
    assert status == 200 and body["status"] == "finished" and body["result"] == {"type": "array", "data": []}
    assert backend.seen == []
    line = _log(tmp_path)[-1]
    assert (line["id"], line["origin"], line["tripwire"], line["ok"]) == ("9001", "extra", True, True)
    assert line["params_raw"] == [{"param_name": "pid", "param_value": "4242"}]


def test_invisible_entry_gets_the_same_envelope_as_a_missing_one(tmp_path):
    app, backend = _app(tmp_path)
    _s1, hidden = _invoke(app, "611")
    _s2, missing = _invoke(app, "612")
    assert hidden["status"] == missing["status"] == "failed" and "result" not in hidden
    assert hidden["msg"].replace("611", "612") == missing["msg"]
    assert backend.seen == []
    assert _invoke(app, "611", ip=STANDBY)[1]["status"] == "finished"


def test_multi_statement_body_is_refused_like_the_site(tmp_path):
    app, backend = _app(tmp_path)
    status, body = _invoke(app, "9008")
    assert status == 400 and body["msg"] == server.BANK_EXEC_FAILED and backend.seen == []


def test_access_log_fields_for_ours_and_extra(tmp_path):
    app, _b = _app(tmp_path)
    _invoke(app, "1")
    _invoke(app, "527", [("n", "5")])
    _invoke(app, "99999")
    ours, extra, unknown = _log(tmp_path)
    assert (ours["id"], ours["origin"], ours["tripwire"]) == ("1", "ours", False) and "params_raw" not in ours
    assert extra["origin"] == "extra" and extra["params_raw"] == [{"param_name": "n", "param_value": "5"}]
    assert (unknown["origin"], unknown["script"], unknown["ok"]) == (None, None, False)


def test_ours_params_raw_only_with_access_log_params(tmp_path):
    app, _b = _app(tmp_path, log_params=True)
    _invoke(app, "1")
    assert _log(tmp_path)[-1]["params_raw"] == []


def test_drop_and_list_cmd_reach_both_interfaces(tmp_path):
    app, _b = _app(tmp_path, drop=("527",), list_cmd=wc.ListCmd.parse("omit"))
    items = _list(app)
    assert "527" not in {i["id"] for i in items} and all("cmd" not in i for i in items)
    assert _invoke(app, "527", [("n", "1")])[1]["status"] == "failed"


# ---------------------------------------------------------------- 命令行与世界文件

def test_cli_defaults_and_switches():
    args = mock_main.build_parser().parse_args([])
    assert args.reject_multi_statement is True and args.list_cmd == "" and args.pad_entries == 0
    args = mock_main.build_parser().parse_args(["--no-reject-multi-statement", "--extra-scripts", "a.yaml",
                                                "--extra-scripts", "b.yaml", "--drop", "601", "--watch-db"])
    assert (args.reject_multi_statement, args.extra_scripts, args.drop, args.watch_db) == (
        False, ["a.yaml", "b.yaml"], ["601"], True)


def test_build_merges_cli_and_world_section(tmp_path):
    store = ScriptStore(tmp_path / "wl.db")
    args = mock_main.build_parser().parse_args(["--extra-dir", str(GROUPS), "--extra-groups", "tripwires",
                                                "--drop", "9002", "--pad-entries", "2"])
    opts = wl_setup.build(args, store, {"extra": ["site_samples"], "drop": ["601"], "list_cmd": "omit"})
    wl = wc.Whitelist(store, opts)
    ids = {e.id for e in wl.entries()}
    assert {"527", "9001"} <= ids and not {"601", "9002"} & ids and str(opts.list_cmd) == "omit"
    assert sum(1 for e in wl.entries() if e.group == "pad") == 2
    args = mock_main.build_parser().parse_args(["--extra-dir", str(GROUPS), "--list-cmd", "empty"])
    assert str(wl_setup.build(args, store, {"list_cmd": "omit"}).list_cmd) == "empty"     # 命令行优先


@pytest.mark.parametrize("section, fragment", [({"extras": []}, "不认识的键"), ({"extra": "site_samples"}, "字符串列表"),
                                               ({"list_cmd": "half"}, "--list-cmd")])
def test_bad_world_section_is_reported(tmp_path, section, fragment):
    args = mock_main.build_parser().parse_args(["--extra-dir", str(GROUPS)])
    with pytest.raises(ValueError, match=fragment):
        wl_setup.build(args, ScriptStore(tmp_path / "wl.db"), section)


def test_main_exits_2_on_bad_switches(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRMP_AUTH_TOKEN", TOKEN)
    rc = mock_main.main(["--db", str(tmp_path / "wl.db"), "--instances", str(tmp_path / "none.yaml"),
                         "--list-cmd", "truncate:0"])
    assert rc == 2 and "白名单开关有问题" in capsys.readouterr().err
    rc = mock_main.main(["--db", str(tmp_path / "wl.db"), "--instances", str(tmp_path / "none.yaml"),
                         "--extra-dir", str(GROUPS), "--extra-groups", "nope"])
    assert rc == 2


def test_banner_lists_extras_shifts_and_traps(tmp_path):
    store = ScriptStore(tmp_path / "wl.db")
    for i in range(60):
        store.register(ScriptRecord(script_name="x.s%02d" % i, script_content="SELECT 1 AS x"))
    args = mock_main.build_parser().parse_args(["--extra-dir", str(GROUPS), "--extra-groups", "site_samples,tripwires"])
    lines = "\n".join(wl_setup.describe(wc.Whitelist(store, wl_setup.build(args, store))))
    assert "site_samples(11)" in lines and "tripwires(9)" in lines
    assert "id=56" in lines and "10056" in lines and "9001" in lines and "9009" not in lines.split("陷阱条目")[1]
    assert "adhoc.*" in lines                                                  # 没引入 adhoc_pack:基础库的 adhoc.* 藏起来


def test_world_extra_may_name_a_scene_local_group_file(tmp_path):
    scene = tmp_path / "scene"
    scene.mkdir()
    (scene / "extra.yaml").write_text("group: scene_only\nentries:\n  - {id: '6100', name: 题目专用条目, "
                                      "cmd: 'select 1 as x'}\n", encoding="utf-8")
    store = ScriptStore(tmp_path / "wl.db")
    args = mock_main.build_parser().parse_args(["--extra-dir", str(GROUPS)])
    wl = wc.Whitelist(store, wl_setup.build(args, store, {"extra": ["site_samples", "./extra.yaml"]}, scene))
    names = {e.id: (e.name, e.origin) for e in wl.entries()}
    assert names["6100"] == ("题目专用条目", "extra") and "527" in names
    with pytest.raises(ValueError, match="组文件不存在"):
        wl_setup.build(args, store, {"extra": ["./missing.yaml"]}, scene)
