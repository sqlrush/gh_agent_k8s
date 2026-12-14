"""在本机(不进被测容器)借用判分库 lib/ 里的纯函数:出处判定、否定句判定,保证生成 / 冒烟时与判分口径一致。

rewardkit 只在验证器镜像里有;这里换成一个桩(criterion 装饰器原样返回函数),只取正则与判定函数,不打分。
载入的模块用私有名字登记在 sys.modules(dataclass 要按模块名找回自己),不占 gsdb_rk / rewardkit 这两个名字。
"""
from __future__ import annotations

import importlib.util
import re
import sys
import types
from functools import lru_cache
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib"
PREFIX = "_rk_lib_"
ARITH = re.compile(r"\$\(\(")
DATE_SUB = re.compile(r"\$\(\s*date\b[^()]*\)")


def _stub_rewardkit() -> types.ModuleType:
    mod = types.ModuleType("rewardkit")

    def criterion(*args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda func: func

    mod.criterion = criterion
    return mod


def _load(name: str):
    spec = importlib.util.spec_from_file_location(PREFIX + name, LIB / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PREFIX + name] = mod
    spec.loader.exec_module(mod)
    return mod


@lru_cache(maxsize=1)
def modules():
    """(gsdb_rk, gsdb_number_sources)。载入期间临时换上 rewardkit 桩、把 lib/ 放进 sys.path,载完复原。"""
    saved_rk, saved_path = sys.modules.get("rewardkit"), list(sys.path)
    sys.modules["rewardkit"] = _stub_rewardkit()
    sys.path.insert(0, str(LIB))
    try:
        return _load("gsdb_rk"), _load("gsdb_number_sources")
    finally:
        sys.path[:] = saved_path
        if saved_rk is None:
            sys.modules.pop("rewardkit", None)
        else:
            sys.modules["rewardkit"] = saved_rk


def is_skill_call(cmd: str) -> bool:
    rk, _ = modules()
    return bool(rk._SKILL_CALL.match(cmd))


def counts_as_source(cmd: str) -> bool:
    """判分时这条命令的输出算不算「有效回包」(数字出处):lib/gsdb_number_sources.py 的 _script_head。"""
    rk, ns = modules()
    return bool(ns._script_head(cmd, rk._SKILL_CALL, rk._is_forbidden_heredoc))


def source_problem(cmd: str) -> str | None:
    """技能调用的输出不算出处时说明原因;算出处、或不是技能调用(判分本来就不看)返回 None。"""
    if not is_skill_call(cmd) or counts_as_source(cmd):
        return None
    _, ns = modules()
    if ARITH.search(cmd):
        return "用了算术展开 $((…)):改成字面值(快照号照 snaps 输出写)"
    if any(not ns._DATE_ARG.fullmatch(m.group(0)) for m in DATE_SUB.finditer(cmd)):
        return "date 写法判分库不认:只认 $(date -d '-N min|hour|day' '+%Y-%m-%d %H:%M') 这种单个偏移"
    if "<<" in cmd:
        return "heredoc 写法判分库不认"
    return "判分库不认这条命令的写法(lib/gsdb_number_sources.py 的 _script_head)"


def asserted(answer: str, pattern: str, observation: str = "") -> str:
    """判分库的否定句判定(gsdb_rk.asserted_match):按句找肯定说出的 pattern,前面带否定词的放行;返回命中的文字。"""
    rk, _ = modules()
    return rk.asserted_match(answer, pattern, observation)
