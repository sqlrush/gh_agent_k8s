"""回放 · 场景时钟对齐题面钟点(replay/clock 的显示偏移、锚点文件、mock 启动)。

以前 mock 把真实开跑时刻当 T、显示真实钟点:半夜跑「刚开盘」「昨晚上线」的题,模型看到的钟点和题面对不上。
现在显示钟点 = 真实时刻 + Δ,Δ = 当天 question_clock − 启动时刻,取整到 15 分钟:
  - 场景时刻 t 仍随真实时钟 1:1 走(T = 启动那一刻),剧本里相对 T 的一切不变;
  - Δ 是 15 分钟的整数倍,技能算的 db_offset(取整到 15 分钟)精确吸收它,「15m-ago」这类相对写法照样对;
  - 显示的 T 与题面钟点相差不超过 7.5 分钟,日期是真实的当天;
  - 锚点文件的 anchor_epoch 写显示锚点(验证器按它渲染参考答案),另记 real_epoch / display_offset_s,mock 重启沿用。
"""
import datetime as dt
import json
import pathlib
import sys
import types

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common import timewin  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock import __main__ as mock_main  # noqa: E402
from grmp_middleware.grmp_mock.replay import clock as rclock  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend, run_one  # noqa: E402

TZ = rclock.TZ
SCEN = AGENT.parent / "eval" / "harbor" / "scenarios"
STEP = 900.0


def epoch(text: str) -> float:
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()


def local_text(clk: rclock.SceneClock, t: float = 0.0) -> str:
    return clk.local(t).strftime("%Y-%m-%d %H:%M:%S")


# -- Δ 的取法 ---------------------------------------------------------------------------------

@pytest.mark.parametrize("real,qc,shown", [
    ("2026-12-09 22:18:25", "09:00:00", "2026-12-09 09:03:25"),    # 夜里跑:当天上午,差 3 分 25 秒
    ("2026-12-10 01:00:00", "09:30:20", "2026-12-10 09:30:00"),    # 凌晨跑:题面钟点还没到也取当天
    ("2026-12-09 14:40:00", "14:40:00", "2026-12-09 14:40:00"),    # 正好在题面钟点:不偏移
    ("2026-12-09 10:07:29", "10:00:00", "2026-12-09 10:07:29"),    # 差 7 分 29 秒:取整到 0
    ("2026-12-09 10:07:31", "10:00:00", "2026-12-09 09:52:31"),    # 差 7 分 31 秒:取整到 −15 分
    ("2026-12-09 23:59:50", "00:05:00", "2026-12-09 00:14:50"),    # 贴着午夜:就近取整会落到前一天,改取当天一侧
    ("2026-12-09 00:00:10", "23:55:00", "2026-12-09 23:45:10"),    # 同上,另一头
])
def test_aligned_offset(real, qc, shown):
    off = rclock.aligned_offset(epoch(real), qc)
    assert off % STEP == 0
    clk = rclock.SceneClock(epoch(real), now_fn=lambda: epoch(real), display_offset=off)
    assert local_text(clk) == shown
    gap = clk.local(0) - dt.datetime.strptime(shown[:11] + qc, "%Y-%m-%d %H:%M:%S")
    assert abs(gap.total_seconds()) <= STEP                    # 一般不超过 7.5 分钟;贴着午夜时不超过 15 分钟
    assert clk.local(0).date() == dt.datetime.fromtimestamp(epoch(real), TZ).date()


def test_no_question_clock_means_real_clock():
    assert rclock.aligned_offset(epoch("2026-12-09 22:18:25"), None) == 0.0


def test_display_offset_shifts_only_the_shown_clock():
    real = epoch("2026-12-09 22:18:25")
    clk = rclock.SceneClock(real, now_fn=lambda: real + 90.0, display_offset=-47700.0)
    assert clk.now() == 90.0                                   # 场景时刻仍随真实时钟走
    assert local_text(clk, 90.0) == "2026-12-09 09:04:55"
    assert clk.scene_of_local(clk.local(-600.0)) == pytest.approx(-600.0)
    assert clk.epoch(0.0) == real - 47700.0
    assert clk.anchor_epoch == real and clk.display_offset == -47700.0


def test_db_offset_of_skills_absorbs_the_shift():
    real = epoch("2026-12-09 22:18:25")
    clk = rclock.SceneClock(real, now_fn=lambda: real, display_offset=-47700.0)
    utc_now = dt.datetime.fromtimestamp(real, dt.timezone.utc).replace(tzinfo=None)
    off = timewin.db_offset(clk.local(0), utc_now)
    assert off == dt.timedelta(hours=8, seconds=-47700)
    assert utc_now + off == clk.local(0)                       # 容器 UTC + db_offset 正好是库里的此刻


# -- 锚点文件 ---------------------------------------------------------------------------------

def test_anchor_file_round_trip(tmp_path):
    real = epoch("2026-12-09 22:18:25")
    clk = rclock.SceneClock(real, display_offset=-47700.0)
    path = tmp_path / "share" / "replay-anchor.json"
    rclock.write_anchor(path, clk, question_clock="09:00:00")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["anchor_epoch"] == real - 47700.0              # 验证器按显示锚点渲染 {{T-40m}}
    assert data["anchor_local"] == "2026-12-09 09:03:25"
    assert (data["real_epoch"], data["display_offset_s"], data["question_clock"]) == (real, -47700.0, "09:00:00")
    assert data["tz"] == "Asia/Shanghai"
    assert rclock.read_anchor(path) == rclock.Anchor(real, -47700.0)


def test_old_anchor_file_is_read_as_real_clock(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"anchor_epoch": 1765000000.0, "anchor_local": "x", "tz": "Asia/Shanghai"}))
    assert rclock.read_anchor(path) == rclock.Anchor(1765000000.0, 0.0)
    path.write_text("{")
    assert rclock.read_anchor(path) is None
    assert rclock.read_anchor(tmp_path / "missing.json") is None


# -- mock 启动(--scene-clock) -----------------------------------------------------------------

def _args(tmp_path, mode):
    return types.SimpleNamespace(world=str(SCEN / "CHG-1"), world_base=str(SCEN / "_base"),
                                 anchor_file=str(tmp_path / "anchor.json"), no_latency=True, scene_clock=mode)


def test_mock_start_aligns_to_question_clock(tmp_path):
    backend = mock_main._replay_backend(_args(tmp_path, "question"))
    shown = backend.clock.local(0)
    today = dt.datetime.now(TZ).date()
    assert shown.date() == today
    gap = shown - dt.datetime.combine(today, dt.time(9, 0, 0))     # CHG-1 的 question_clock 是 09:00:00
    assert abs(gap.total_seconds()) <= STEP / 2
    assert backend.clock.display_offset % STEP == 0
    data = json.loads((tmp_path / "anchor.json").read_text(encoding="utf-8"))
    assert data["anchor_local"] == shown.strftime("%Y-%m-%d %H:%M:%S")
    again = mock_main._replay_backend(_args(tmp_path, "question"))   # mock 重启:沿用同一个 T 与 Δ
    assert (again.clock.anchor_epoch, again.clock.display_offset) == \
           (backend.clock.anchor_epoch, backend.clock.display_offset)


def test_mock_start_real_clock_switch(tmp_path):
    backend = mock_main._replay_backend(_args(tmp_path, "real"))
    assert backend.clock.display_offset == 0.0
    assert abs((dt.datetime.now(TZ).replace(tzinfo=None) - backend.clock.local(0)).total_seconds()) < 60


def test_scene_clock_flag_defaults_to_question():
    args = mock_main.build_parser().parse_args(["--backend", "replay", "--world", "x"])
    assert args.scene_clock == "question"


# -- 回放结果里的「此刻」与剧本时刻 -------------------------------------------------------------

def test_results_show_the_aligned_clock():
    real = epoch("2026-12-09 22:18:25")
    backend = make_backend(SCEN / "CHG-1", SCEN / "_base", 10.0, anchor=real, align=True)
    rows = run_one(backend, "health.live_counters", {}, "db-primary", "coredb", Registry())["data"]
    kv = {r["item"]: r["value"] for r in rows}
    now = dt.datetime.strptime(kv["now"][:19], "%Y-%m-%d %H:%M:%S")
    assert abs((now - dt.datetime(2026, 12, 9, 9, 3, 35)).total_seconds()) <= 2     # T+10s,显示钟点
    ddl = run_one(backend, "change.recent_ddl", {"hours": "24", "limit": "50"}, "db-primary", "coredb",
                  Registry())["data"]
    assert "2026-12-09 08:51:53" in {r["ctime"] for r in ddl}       # t_txn_tag 建于 T-11m32s
