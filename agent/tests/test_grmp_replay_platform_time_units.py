"""回放 · 平台时间(replay/model/platform_time.py):平台给真实绝对时刻,不是显示钟点。

显示钟点 = 真实时刻 + Δ(场景时钟的显示偏移,对齐题面钟点)。平台的毫秒时间戳、Z 串、+0800 串都写真实时刻;
请求里的时间参数是真实时刻,反向加回 Δ 再换场景时刻。Δ = 0 与 Δ ≠ 0 两种时钟各核一遍,并核 State 的显示偏移
能从场景时钟(或另一个 State)取到。
剧本帧与显示帧:D0 时刻、每晚备份按剧本帧(题面钟点那一套);给调用方看的窗口字符串按余数换到显示帧,精确到分。
"""
import datetime as _dt
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay import timespec  # noqa: E402
from grmp_middleware.grmp_mock.replay.check_clock import RealTime  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0                     # T 的真实时刻:2025-12-06 05:46:40 UTC
UTC = _dt.timezone.utc
TZ8 = _dt.timezone(_dt.timedelta(hours=8))


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _st(model, delta, inst="db-primary"):
    return State(model, inst, 10.0, "postgres", FixedClock(ANCHOR, 10.0, delta).local)


@pytest.mark.parametrize("delta", [0.0, -27900.0, 900.0])
def test_platform_times_are_real_instants(model, delta):
    st = _st(model, delta)
    assert st.display_offset == delta
    assert pt.epoch_ms(st, -600.0) == int((ANCHOR - 600.0) * 1000)
    real = _dt.datetime.fromtimestamp(ANCHOR - 600.0, UTC)
    assert pt.iso_z(st, -600.0) == real.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert pt.utc_text(st, -600.0) == real.strftime("%Y-%m-%d %H:%M:%S +0000")
    assert pt.iso_offset(st, -600.0) == real.astimezone(TZ8).strftime("%Y-%m-%dT%H:%M:%S+0800")
    assert pt.utc_date(st, -600.0) == real.strftime("%Y-%m-%d")
    # 库钟(显示钟点)= 真实时刻 + 8 小时 + Δ:产品按登录时测的偏移换回来,正好是库内看到的那一刻
    db = real.replace(tzinfo=None) + _dt.timedelta(hours=8, seconds=delta)
    assert st.local(-600.0) == db


@pytest.mark.parametrize("delta", [0.0, -27900.0])
def test_request_times_are_read_as_real_instants(model, delta):
    st = _st(model, delta)
    ms = int((ANCHOR - 3600.0) * 1000)
    assert pt.parse_time(st, ms) == pytest.approx(-3600.0)
    assert pt.parse_time(st, str(ms)) == pytest.approx(-3600.0)
    real = _dt.datetime.fromtimestamp(ANCHOR - 3600.0, UTC)
    for text in (real.strftime("%Y-%m-%dT%H:%M:%SZ"), real.strftime("%Y-%m-%d %H:%M:%S"),
                 real.astimezone(TZ8).strftime("%Y-%m-%dT%H:%M:%S+0800")):
        assert pt.parse_time(st, text) == pytest.approx(-3600.0), text
    assert pt.parse_epoch(ms) == pytest.approx(ANCHOR - 3600.0)
    assert pt.scene_of_epoch(st, ANCHOR + 5.0) == pytest.approx(5.0)


def test_display_offset_follows_the_clock_through_states(model):
    st = _st(model, -27900.0)
    other = State(model, "db-standby1", st.t, "postgres", st.local)
    assert other.display_offset == -27900.0
    assert State(model, "db-primary", 0.0, "postgres", lambda t: st.local(t)).display_offset == 0.0


def test_grid_is_aligned_on_real_instants(model):
    st = _st(model, -27900.0)
    pts = pt.grid(st, -125.0, 10.0, 60.0)
    assert pts and all(abs((ANCHOR + x) % 60.0) < 1e-6 for x in pts)


@pytest.mark.parametrize("delta", [0.0, -27900.0])
def test_check_clock_matches_the_product_rule(model, delta):
    """检查用的 RealTime 与回放无关:场景时刻 = 真实时刻 − T 的真实时刻;与 platform_time 的结果一致。"""
    st = _st(model, delta)
    rt = RealTime.of(FixedClock(ANCHOR, 10.0, delta))
    assert RealTime.of_state(st).anchor == pytest.approx(ANCHOR)
    assert rt.epoch_ms(-600.0) == pt.epoch_ms(st, -600.0)
    assert rt.scene_text(pt.iso_offset(st, -600.0)) == pytest.approx(-600.0)


# -- 剧本帧与显示帧:挂钟写法同在一个框架里 ---------------------------------------------------------

def test_frame_shift_is_display_minus_question_clock(model):
    """LCK-3 的题面钟点 10:00;这里的时钟显示钟点 = 真实时刻(13:46:40),余数 3 小时 46 分 40 秒。"""
    st = _st(model, 0.0)
    assert st.local(0.0).strftime("%H:%M:%S") == "13:46:40"
    assert pt.frame_shift(st) == pytest.approx(3 * 3600 + 46 * 60 + 40)
    d0 = timespec.at("D0 09:30", model.doc.question_clock)
    assert st.local(d0).strftime("%H:%M:%S") == "13:16:40"                 # D0 时刻按剧本帧,显示时平移余数
    assert pt.story_local(st, d0).strftime("%H:%M:%S") == "09:30:00"
    assert pt.scene_of_story(st, pt.story_local(st, d0)) == pytest.approx(d0)
    assert pt.story_local(st, pt.day_start(st, 0.0)).strftime("%H:%M:%S") == "00:00:00"


def test_shown_clocks_follow_the_frame_shift(model):
    st = _st(model, 0.0)
    assert pt.shown_clock(st, "01:30") == "05:16" and pt.shown_clock(st, "22:30") == "02:16"   # 向下取整到分、跨零点回绕
    assert pt.shown_window(st, "09:30-10:30") == "13:16-14:16"
    detail = {"start_time": ["01:30-02:30", "09:30-10:30"], "note": "09:30-10:30 以后", "n": 3}
    assert pt.shown_detail(st, detail) == {"start_time": ["05:16-06:16", "13:16-14:16"], "note": "09:30-10:30 以后",
                                           "n": 3}
    assert detail["start_time"] == ["01:30-02:30", "09:30-10:30"]                      # 不改入参
    assert pt.in_window(5 * 3600 + 16 * 60 + 40, "05:16-06:16") and not pt.in_window(6 * 3600 + 17 * 60, "05:16-06:16")
    assert pt.in_window(30 * 60, "23:30-00:45") and not pt.in_window(3600, "23:30-00:45")


def test_no_question_clock_means_no_shift(model):
    st = _st(model, 0.0)
    bare = SimpleNamespace(model=SimpleNamespace(doc=SimpleNamespace(question_clock=None)), local=st.local)
    assert pt.frame_shift(bare) == 0.0 and pt.shown_clock(bare, "01:30") == "01:30"
