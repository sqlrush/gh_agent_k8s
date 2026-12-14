"""回放 · 参数表里的 pgxc_node_name 按实例给(model/env_params._PER_INSTANCE)。

真库每个实例的配置文件里写自己的节点名:pg_settings.pgxc_node_name 的 setting / reset_val = 本实例节点名,
source = configuration file;主、备各是各的,与 wdr.node_name(SHOW pgxc_node_name)一致。
世界 params 里即便写了同名参数,也以实例为准。
"""
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_params  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
T = 10.0
NODES = {"db-primary": "dn_6001", "db-standby1": "dn_6002", "db-standby2": "dn_6003"}


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


@pytest.fixture(scope="module")
def backend(model):
    return ReplayBackend(model, FixedClock(ANCHOR, T), latency=False)


def _row(rows, name="pgxc_node_name"):
    hits = [r for r in rows if r["name"] == name]
    assert len(hits) == 1
    return hits[0]


@pytest.mark.parametrize("inst", sorted(NODES))
def test_config_settings_reports_own_node_name(backend, inst):
    rows = run_one(backend, "config.settings", {}, inst, "postgres", Registry())["data"]
    row = _row(rows)
    assert (row["setting"], row["reset_val"], row["source"]) == (NODES[inst], NODES[inst], "configuration file")
    assert row["boot_val"] == "" and row["context"] == "postmaster"


@pytest.mark.parametrize("inst", sorted(NODES))
def test_settings_agree_with_show(backend, inst):
    shown = run_one(backend, "wdr.node_name", {}, inst, "postgres", Registry())["data"]
    rows = run_one(backend, "config.settings", {}, inst, "postgres", Registry())["data"]
    assert shown == [{"pgxc_node_name": _row(rows)["setting"]}]


def test_instance_value_wins_over_world_params(model, backend):
    st = State(model, "db-standby1", T, "postgres", backend.clock.local)
    meta = env_params.meta_of(st, "pgxc_node_name")
    assert env_params.instance_value(st, "pgxc_node_name", meta, T) == ("dn_6002", "configuration file")
    assert "pgxc_node_name" in env_params.all_names(st)


def test_node_name_counts_as_nondefault(model, backend):
    """真库里 reset_val(节点名)不同于 boot_val(空),env.fingerprint 的非默认参数口径会算上它。"""
    st = State(model, "db-primary", T, "postgres", backend.clock.local)
    names = {r.name for r in env_params.nondefault(env_params.session_rows(st, T))}
    assert "pgxc_node_name" in names
