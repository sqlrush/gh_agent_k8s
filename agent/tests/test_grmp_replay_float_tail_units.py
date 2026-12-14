"""回放 · 取值不带 Python 浮点尾巴(replay/formatting 的 15 位有效数字、check 的「浮点尾巴」核对项)。

真库 float8 文本输出 15 位有效数字,numeric 是精确小数,经中间件取回的值不会出现 2404.6900000000023;
回放里年龄、时长这类值是浮点减出来的,渲染前要收掉尾巴。
"""
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from grmp_middleware.grmp_mock.replay import check  # noqa: E402
from grmp_middleware.grmp_mock.replay.formatting import ColumnFormat, render  # noqa: E402

FLOAT = ColumnFormat("xact_age_s", "float")


@pytest.mark.parametrize("value,text", [
    (2404.6900000000023, "2404.69"),
    (88.0000199999995, "88.00002"),
    (0.1 + 0.2, "0.3"),
    (45, "45.0"),                         # 整数值照旧带 .0(与真后端 str(float) 一致)
    (-1.0, "-1.0"),
    (1 / 3, "0.333333333333333"),
    (1796827539.226197, "1796827539.226197"),   # 微秒精度的 epoch 原样
    (2.0 ** 0.5, "1.4142135623731"),            # 不是时长的值:15 位有效数字
])
def test_float_columns_have_no_tail(value, text):
    assert render(value, FLOAT) == text


def test_float_nan_and_inf_pass_through():
    assert render(float("nan"), FLOAT) == "nan"
    assert render(float("inf"), FLOAT) == "inf"


@pytest.mark.parametrize("value,scale,text", [
    (88.0000199999995, None, "88.00002"),
    (2404.6900000000023, None, "2404.69"),
    (12.0, None, "12"),
    (2.675, 2, "2.68"),
    (2404.6900000000023, 3, "2404.690"),
])
def test_numeric_columns_have_no_tail(value, scale, text):
    assert render(value, ColumnFormat("v", "numeric", scale)) == text


@pytest.mark.parametrize("text,tail", [
    ("2404.6900000000023", True),
    ("0.30000000000000004", True),
    ("123.45999999999999", True),
    ("年龄 3087.8859999999986 秒", True),
    ("1.0000000000000000", False),         # numeric 除法的定长小数,不是尾巴
    ("2404.69", False),
    ("1796827539.226197", False),
])
def test_check_flags_float_tails(text, tail):
    assert bool(check._FLOAT_TAIL.search(text)) is tail
