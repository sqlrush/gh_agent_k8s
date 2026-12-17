#!/usr/bin/env python3
"""回放冒烟:不起 docker、不花钱。在本机起回放 mock,照技能的真实入口跑题目的标准解(和追加命令),查技能自报的异常。

    cd eval/harbor
    $HOME/p2venv/bin/python bin/replay_smoke.py SQL-3
    $HOME/p2venv/bin/python bin/replay_smoke.py LCK-3 \\
        --extra 'python3 $GSDB_SKILLS_DIR/gaussdb-lockwait/scripts/lockwait.py --session {session}'

步骤:
  1. 用本版 registry(agent/scripts/registry)生成白名单 sqlite;--wl-db 可以换成现成的,--wl-drop 按模式删脚本
     (同 EVAL_WL_DROP,经 env/grmp/replay_wl.py);
  2. 在 127.0.0.1 的随机空闲端口起回放 mock(--backend replay,本题目录叠在 _base 上),锚点写到输出目录,
     等锚点写好、端口能连上再往下走;
  3. 生成临时的 GSDB_HOME/config.yaml:实例别名照抄 env/gdaa/replay.yaml,api_connection 指向这个端口;
  4. 逐条跑命令:先跑题目的 oracle/solve.sh(写法同 bin/oracle_run.py:{session} {begin_snap} 这类占位符、
     heredoc、FANOUT、EXPECT_EXIT),再跑 --extra-file、--extra;命令里没有登录时,开头补一条 login --alias db-primary。
     $(date -d '-25 hour' '+%Y-%m-%d %H:%M') 在 Python 里按显示钟点的此刻展开(mock 默认把显示钟点对齐题面钟点,
     此刻 = 真实此刻 + 锚点文件的 display_offset_s;Mac 的 date 不支持 -d,也不知道这个偏移)。技能路径(/data/config/opencode/skills/…、
     $GSDB_SKILLS_DIR/…)换成仓库的 agent/skills/,python3 换成跑本脚本的解释器;
  5. 每条命令记下退出码、耗时、场景时刻、输出,以及这条命令期间的中间件调用;查 Traceback、技能自报的异常字样
     (ANOMALIES)、中间件调用失败、mock 日志里的 [REPLAY] 告警。「降级的维度 / 无法查询的部分」全是本来就回看
     不了的维度时(EXPECTED_BLIND:时段体检终点在过去时的瞬时维度、内存分析 history 模式的实时视图)记成提示,不算失败;
     另外用判分库的出处判定(lib/gsdb_number_sources.py 的 _script_head,经 bin/rk_lib.py)预判每条技能调用的输出
     算不算「有效回包」:不算(date 写法不认、算术展开 $((…)) 等)也记成提示 —— 回答里的数字不能以它为出处;
  6. 可选:世界剧本顶层登记了 fault_window(或命令行给了 --fault-window)时,首诊每行「评估：起 ~ 止」都要与
     这段故障时段有交集,没有就算失败(bin/smoke_window.py;oracle_check 用绝对时刻,查不出时段换算错);
  7. 结束时按 PID 停掉 mock。输出目录里有每条命令的全文(NN.txt)、mock.log、access.jsonl、summary.json。

巡检题(场景目录有 trigger.json,bin/smoke_inspect.py):照标准解模式合成一个会话,注入插件会注入的会话环境
(INSPECT_SESSION_ID 等,报文按锚点渲染),INSPECT_WORK 设到 <输出目录>/inspect-work;环境变量里传了的就用外面的。
命令里有 inspect.py start 时不补 login(start 自己登录,{session} 取回执里的 --session)。--variant L0 跑 L0 变体:
报文只留 instance,标准解用场景的 oracle-L0/(没有就用 oracle/ 并提示)。

退出码:0 全部通过;1 有命令失败、有异常,或 --expect 没匹配到;2 用法或环境问题(mock 起不来等)。
令牌每次随机生成,只经环境变量传给 mock 和技能,不写进文件和命令行。
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from runpy import run_path

HARBOR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARBOR / "bin"))
import rk_lib  # noqa: E402  同目录:借判分库的出处判定(_script_head)
import smoke_inspect  # noqa: E402  同目录:巡检题的会话环境、L0 变体、标准解目录
import smoke_window  # noqa: E402  同目录:首诊评估时段与登记的故障时段核对
AGENT = HARBOR.parents[1] / "agent"
SKILLS = AGENT / "skills"
REGISTRY = AGENT / "scripts" / "registry"
SCENARIOS = HARBOR / "scenarios"
GDAA_REPLAY = HARBOR / "env" / "gdaa" / "replay.yaml"
REPLAY_WL = HARBOR / "env" / "grmp" / "replay_wl.py"
ORACLE_RUN = HARBOR / "bin" / "oracle_run.py"

PATH_PREFIX = "/example/grmp/diagnostic/agent"      # 与 env/compose/services.yaml 的 GRMP_PATH_PREFIX 一致
DEFAULT_MOCK_FLAGS = "--bank-like"                  # 与 services.yaml 里 grmp-replay 的 MOCK_FLAGS 默认值一致
SHANGHAI = dt.timezone(dt.timedelta(hours=8), "Asia/Shanghai")
LOGIN = "python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary"
LOGIN_SCRIPT = "gaussdb-login/scripts/login.py"
SKILL_PREFIX = re.compile(r"(?:/data/config/opencode/skills|/root/\.config/opencode/skills|~/\.config/opencode/skills)/")
PLACEHOLDER = re.compile(r"\{(session|ledger|lock_eid|root_session|share_eid|plan_eid|begin_snap|end_snap)\}")
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
START_TIMEOUT_S = 90
STOP_GRACE_S = 5

# 技能自报的异常字样。每一条都取自技能代码里真实输出的文案,文案改了要同步改这里。
ANOMALIES = (
    ("Python 异常栈", r"Traceback \(most recent call last\)"),
    # common/grmp/stale.py:SECTION_TITLE「## 白名单没对齐」、error_line「error: 白名单没对齐:」、short_reason
    ("白名单没对齐", r"白名单没对齐"),
    # common/grmp/stale.py Guard.run:取回的行缺本版新加的列(中间件上还是旧正文)
    ("缺本版新加的列", r"缺本版新加的列"),
    # gaussdb-health/scripts/report.py、gaussdb-wdr/scripts/report.py:「- 降级（不可用）的维度：」
    ("降级的维度", r"降级（不可用）的维度"),
    # common/limits.py unavailable_section、gaussdb-health/scripts/report.py、gaussdb-wdr/scripts/wdr_degrade.py
    ("无法查询的部分", r"无法查询的部分"),
    # gaussdb-health/scripts/report.py _missing_section / _collection_notes:子 skill 失败时「## 本次未采集到的维度」
    # 下面逐条列「- **gaussdb-xxx**：原因」,Collection Notes 写「采集失败的子 skill」(全部成功时这一节写「无：…」,不算)
    ("未采集到的维度", r"本次未采集到的维度\n\n- \*\*|采集失败的子 skill"),
    # gaussdb-{sqlfetch,explain,sqltune,sqlreview,proctune}/scripts/sqlfetch.py:statement_history 不可用时的降级
    ("statement_history 降级", r"降级到 `?dbe_perf\.statement"),
    # gaussdb-health/scripts/collectors.py、wal.py、walslots.py,gaussdb-sqltune/scripts/resolve.py:取回的值解析不出
    ("值解析不出", r"解析不出"),
    # grmp_mock/server.py BANK_EXEC_FAILED(--bank-like 时执行失败只回这一句),common/grmp/hints.py MIDDLEWARE_ONLY
    ("中间件执行失败", r"agent诊断脚本执行失败"),
)
# grmp_mock/replay/backend.py:「[REPLAY] 脚本 … 没有投影器」「[REPLAY] 脚本 … 的投影列与脚本定义不一致」
MOCK_ANOMALY = re.compile(r"\[REPLAY\]|Traceback \(most recent call last\)")

# 本来就回看不了的维度:技能照常输出「降级的维度 / 无法查询的部分」,原因写明是瞬时 / 实时维度 —— 记成提示,不算异常。
# 只认下面这几句原因原文(文案改了要同步改这里,单测对着技能源码核对);别的原因(中间件失败、ASP 没覆盖等)照算异常。
EXPECTED_BLIND = (
    # gaussdb-health/scripts/window.py dims_unavailable_instant():时段体检的终点在过去时,_INSTANT 里的瞬时维度
    # 一律标「回看不了」,原因「这段时间当时没有采集，回看不了：<为什么>。要看这一项，只能在出问题的当时巡检」
    ("时段体检的瞬时维度回看不了", "这段时间当时没有采集，回看不了："),
    # gaussdb-memanalyze/scripts/memanalyze.py _HIST_NOTE:history 模式下 L1/L2/L3 实时视图
    ("内存分析 history 模式的实时视图回看不了", "实时视图，冲高过去后不保留当时的数据，history 模式回看不了"),
)
# gaussdb-health/scripts/window.py _INSTANT 的维度名:Collection Notes 的「降级（不可用）的维度：」只列这几维时放行
INSTANT_DIMS = frozenset({"Connections", "Long & Idle Transactions", "Dead Tuples & Bloat",
                          "Replication / Standby", "Storage Usage"})
# common/limits.py unavailable_section:「## 无法查询的部分」下每个原因一行,直到下一个二级标题
UNAVAILABLE_SECTION = re.compile(r"^## 无法查询的部分[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)
# gaussdb-health/scripts/report.py _collection_notes:「- 降级（不可用）的维度：A、B（原因见「无法查询的部分」）」
DEGRADED_LINE = re.compile(r"降级（不可用）的维度：([^\n（]*)")



class SmokeError(Exception):
    """用法或环境问题:冒烟没法往下跑。"""


@dataclass(frozen=True)
class Step:
    label: str          # 第几条:"03",FANOUT 里的子命令是 "05.2"
    cmd: str            # 按原样(占位符、date、技能路径都还没换)
    expect: int = 0     # 预期退出码(EXPECT_EXIT)


@dataclass(frozen=True)
class Result:
    label: str
    cmd: str                        # 实际执行的命令(展开后)
    rc: int
    expect: int
    seconds: float
    scene_t: float                  # 开始时的场景时刻(相对 T 的秒数)
    calls: int                      # 这条命令期间的中间件调用次数
    failed_calls: tuple[str, ...]
    mock_warnings: tuple[str, ...]
    anomalies: tuple[str, ...]
    notes: tuple[str, ...] = ()     # 放行的提示(本来就回看不了的维度),不算失败

    @property
    def ok(self) -> bool:
        return self.rc == self.expect and not self.anomalies


@dataclass(frozen=True)
class Mock:
    proc: subprocess.Popen
    port: int
    anchor_epoch: float             # T 的真实时刻(场景时刻 = 真实此刻 − 它)
    anchor_local: str               # 模型看到的 T(显示钟点)
    display_offset: float = 0.0     # 显示钟点 − 真实时刻(mock 默认对齐题面钟点)


def _load_oracle_run():
    """标准解的解析与取值规则直接用 bin/oracle_run.py 的(commands / bindings),两边写法不会走样。"""
    spec = importlib.util.spec_from_file_location("_oracle_run_for_smoke", ORACLE_RUN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


oracle_run = _load_oracle_run()
SCENE_TIME = run_path(str(HARBOR / "lib" / "gsdb_scene_time.py"))


# ---------------------------------------------------------------- 命令改写(纯函数)

def _as_smoke_error(fn):
    """gsdb_scene_time 的写法错误(ValueError)→ SmokeError:冒烟没法往下跑。"""
    def wrapped(*args):
        try:
            return fn(*args)
        except ValueError as exc:
            raise SmokeError(str(exc)) from None
    return wrapped


# $(date …) 的展开与标准解在容器里(bin/oracle_run.py)共用 lib/gsdb_scene_time.py 那一份
relative_seconds = _as_smoke_error(SCENE_TIME["relative_seconds"])
date_value = _as_smoke_error(SCENE_TIME["date_value"])
expand_dates = _as_smoke_error(SCENE_TIME["expand_dates"])


def localize(cmd: str, skills: Path = SKILLS) -> str:
    """容器里的技能路径换成仓库里的;$GSDB_SKILLS_DIR 由环境变量给,python3 走 PATH 上指向本解释器的垫片。"""
    return SKILL_PREFIX.sub(str(skills) + "/", cmd)


def fill(cmd: str, values: dict[str, str]) -> str:
    """{session} 这类占位符换成前面命令输出里取到的值(shell 转义);缺哪个报哪个。
    {eid:键} / {eid:键@槽} 按 {ledger} 指向的台账换成证据编号(oracle_run.expand_eids,同一份规则)。"""
    missing = sorted(set(PLACEHOLDER.findall(cmd)) - values.keys())
    if missing:
        raise SmokeError("前面的命令没给出 %s" % "、".join(missing))
    filled = PLACEHOLDER.sub(lambda m: shlex.quote(values[m.group(1)]), cmd)
    try:
        filled = oracle_run.expand_wl_ids(filled, values)       # {wl:名字}:白名单条目编号(v1.7.1)
    except ValueError as exc:
        raise SmokeError("{wl:…} 取不到:%s" % exc) from None
    try:
        return oracle_run.expand_eids(filled, values)
    except ValueError as exc:
        raise SmokeError("{eid:…} 取不到:%s" % exc) from None


def plan(raw: list[str]) -> list[Step]:
    """oracle_run.commands 的结果 → 逐条步骤(FANOUT 拆成子步骤顺序执行,EXPECT_EXIT 作用于下一条)。
    没有登录也没有巡检 start 时开头补一条 login(巡检 start 自己登录,{session} 取它回执里的 --session)。"""
    if not any(LOGIN_SCRIPT in item for item in raw) and not smoke_inspect.starts_inspection(raw):
        raw = [LOGIN, *raw]
    steps: list[Step] = []
    expect, n = 0, 0
    for item in raw:
        if item.startswith("EXPECT_EXIT "):
            expect = int(item.split()[1])
            continue
        n += 1
        if item.startswith("FANOUT:"):
            subs = [c.strip() for c in item[len("FANOUT:"):].split("|||") if c.strip()]
            steps.extend(Step("%02d.%d" % (n, j), c, expect) for j, c in enumerate(subs, 1))
        else:
            steps.append(Step("%02d" % n, item, expect))
        expect = 0
    return steps


def scan(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """输出里出现的异常字样 → (异常标签, 放行的提示)。「降级的维度 / 无法查询的部分」全是本来就回看不了的维度时放行。"""
    anomalies: list[str] = []
    notes: list[str] = []
    for label, pattern in ANOMALIES:
        if not re.search(pattern, text):
            continue
        judge = RELEASABLE.get(label)
        kinds = judge(text) if judge else None
        if kinds is None:
            anomalies.append(label)
        else:
            notes.extend(k for k in kinds if k not in notes)
    return tuple(anomalies), tuple(notes)


def blind_kind(line: str) -> str | None:
    """「无法查询的部分」里的一行 → 它属于哪种本来就回看不了的情形;不属于返回 None。"""
    return next((kind for kind, reason in EXPECTED_BLIND if reason in line), None)


def released_unavailable(text: str) -> tuple[str, ...] | None:
    """「## 无法查询的部分」每一行都是本来就回看不了的维度 → 提示种类;有别的原因、或找不到这一节 → None。"""
    lines = [ln.strip() for body in UNAVAILABLE_SECTION.findall(text) for ln in body.splitlines() if ln.strip()]
    kinds = [blind_kind(ln) for ln in lines]
    if not kinds or None in kinds:
        return None
    return tuple(dict.fromkeys(kinds))


def released_degraded(text: str) -> tuple[str, ...] | None:
    """「降级（不可用）的维度：」每一处列的都只是时段体检的瞬时维度 → 提示种类;否则 None。"""
    found = DEGRADED_LINE.findall(text)
    if not found or len(found) != len(re.findall(r"降级（不可用）的维度", text)):
        return None
    names = {name.strip() for part in found for name in part.split("、")}
    return (EXPECTED_BLIND[0][0],) if names and names <= INSTANT_DIMS else None


RELEASABLE = {"降级的维度": released_degraded, "无法查询的部分": released_unavailable}


def summarize_calls(lines: str) -> tuple[int, tuple[str, ...]]:
    """访问日志的一段 → (调用次数, 失败的调用:脚本(状态): 原文)。"""
    calls, failed = 0, []
    for line in lines.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        calls += 1
        if not entry.get("ok", True):
            msg = (": " + str(entry["msg"])[:80]) if entry.get("msg") else ""
            failed.append("%s(%s)%s" % (entry.get("script") or entry.get("op"), entry.get("status"), msg))
    return calls, tuple(failed)


def side_anomalies(failed: tuple[str, ...], warnings: tuple[str, ...]) -> tuple[str, ...]:
    """中间件那一侧看到的问题:调用失败、mock 日志里的 [REPLAY] 告警 / 异常栈。"""
    found = ("中间件调用失败 %d 次" % len(failed),) if failed else ()
    return found + (("mock 告警 %d 行" % len(warnings),) if warnings else ())


def short(cmd: str, limit: int = 110) -> str:
    text = cmd.splitlines()[0].replace(str(SKILLS) + "/", "")
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---------------------------------------------------------------- 环境:白名单、mock、配置

def clean_env(work: Path, token: str) -> dict[str, str]:
    """mock 与技能共用的环境:去掉代理(本机回环不能走代理)和已有的会话 / 状态目录变量,HOME 指向输出目录。"""
    env = {k: v for k, v in os.environ.items()
           if k not in PROXY_VARS and not k.startswith(("GSDB_", "GDAA_", "GRMP_")) and k != "PYTHONPATH"}
    return {**env, "HOME": str(work / "home"), "GSDB_HOME": str(work / "gsdb_home"), "GSDB_SKILLS_DIR": str(SKILLS),
            "GRMP_AUTH_TOKEN": token, "GRMP_PATH_PREFIX": PATH_PREFIX, "TZ": "Asia/Shanghai",
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "PATH": "%s:%s" % (work / "bin", env.get("PATH", "/usr/bin:/bin")), "PYTHONDONTWRITEBYTECODE": "1"}


def prepare_work(out: str | None, scene: str) -> Path:
    work = Path(out).resolve() if out else Path(tempfile.mkdtemp(prefix="replay-smoke-%s-" % scene))
    for sub in ("bin", "home", "gsdb_home"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    (work / "gsdb_home").chmod(0o700)
    # 垫片用脚本而不是符号链接:符号链接换了目录,虚拟环境(pyvenv.cfg)就认不出来了
    for name in ("python3", "python"):
        shim = work / "bin" / name
        if shim.is_symlink() or shim.exists():
            shim.unlink()
        shim.write_text("#!/bin/sh\nexec %s \"$@\"\n" % shlex.quote(sys.executable), encoding="utf-8")
        shim.chmod(0o755)
    return work


def build_whitelist(work: Path, env: dict[str, str], wl_db: str | None, wl_drop: str) -> Path:
    """白名单 sqlite:默认用本版 registry 现生成(与仓库里的技能对齐);再经 replay_wl.py 删脚本、写可写清单。"""
    db = work / "wl.db"
    if wl_db:
        shutil.copyfile(wl_db, db)
    else:
        db.unlink(missing_ok=True)
        res = subprocess.run([sys.executable, "-m", "grmp_middleware.grmp_register", "--registry", str(REGISTRY),
                              "--db", str(db)], cwd=AGENT, env=env, capture_output=True, text=True)
        (work / "register.log").write_text(res.stdout + res.stderr, encoding="utf-8")
        if res.returncode:
            raise SmokeError("生成白名单失败(见 %s):%s" % (work / "register.log", (res.stderr or res.stdout)[-400:]))
    res = subprocess.run([sys.executable, "-I", str(REPLAY_WL), str(db), str(work / "grmp-writable.json"), "smoke",
                          wl_drop], env=env, capture_output=True, text=True)
    if res.returncode:
        raise SmokeError("处理白名单失败:%s" % (res.stderr or res.stdout)[-400:])
    return db


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def mock_argv(scene: Path, base: Path, work: Path, db: Path, port: int, flags: str) -> list[str]:
    return [sys.executable, "-m", "grmp_middleware.grmp_mock", "--backend", "replay", "--world", str(scene),
            "--world-base", str(base), "--anchor-file", str(work / "anchor.json"), "--bind", "127.0.0.1",
            "--port", str(port), "--db", str(db), "--access-log", str(work / "access.jsonl"),
            "--access-log-params", *shlex.split(flags)]


def _port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def start_mock(argv: list[str], work: Path, env: dict[str, str], port: int) -> Mock:
    """起 mock 并等它就绪(锚点写好、端口能连上);中途退出或超时就停掉并报 mock 日志末尾。"""
    with (work / "mock.log").open("ab") as log:
        proc = subprocess.Popen(argv, cwd=AGENT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    anchor, deadline = work / "anchor.json", time.time() + START_TIMEOUT_S
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SmokeError("回放 mock 退出了(返回 %s),日志末尾:\n%s" % (proc.returncode, log_tail(work / "mock.log")))
        if anchor.is_file() and anchor.stat().st_size > 0 and _port_open(port):
            data = json.loads(anchor.read_text(encoding="utf-8"))
            offset = float(data.get("display_offset_s") or 0.0)
            real = float(data.get("real_epoch", float(data["anchor_epoch"]) - offset))
            return Mock(proc, port, real, str(data.get("anchor_local", "")), offset)
        time.sleep(0.2)
    stop_mock(proc)
    raise SmokeError("回放 mock %d 秒内没就绪,日志末尾:\n%s" % (START_TIMEOUT_S, log_tail(work / "mock.log")))


def stop_mock(proc: subprocess.Popen) -> None:
    """按 PID 停 mock:先 SIGTERM,等几秒还在就 SIGKILL。"""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    print("已结束回放 mock(PID %d,返回 %s)" % (proc.pid, proc.returncode))


def log_tail(path: Path, lines: int = 20) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(没有日志)"


def write_config(gsdb_home: Path, port: int) -> Path:
    """GSDB_HOME/config.yaml:照抄 env/gdaa/replay.yaml 的实例别名,api_connection 指向本机这个端口。"""
    import yaml  # 只在真跑时要(单测不需要)

    doc = yaml.safe_load(GDAA_REPLAY.read_text(encoding="utf-8"))
    api = {**doc["api_connection"][0], "host": "127.0.0.1", "port": port}
    path = gsdb_home / "config.yaml"
    path.write_text("# bin/replay_smoke.py 生成:实例别名同 env/gdaa/replay.yaml,中间件是本机的回放 mock\n"
                    + yaml.safe_dump({**doc, "api_connection": [api]}, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return path


def mock_flags(scene: Path, given: str | None) -> str:
    """--mock-flags 优先;否则用本题 gates.yaml 的 mock.flags;都没有用评测默认的 --bank-like。"""
    if given is not None:
        return given
    gates = scene / "gates.yaml"
    if gates.is_file():
        import yaml

        mock = (yaml.safe_load(gates.read_text(encoding="utf-8")) or {}).get("mock") or {}
        if mock.get("flags"):
            return str(mock["flags"])
    return DEFAULT_MOCK_FLAGS


# ---------------------------------------------------------------- 逐条执行

def execute(cmd: str, env: dict[str, str], cwd: Path, timeout: int) -> tuple[int, str, str]:
    """bash -c 跑一条(heredoc、2>&1 照常可用);超时按进程组(以这条命令的 PID 为组号)结束。"""
    proc = subprocess.Popen(["bash", "-c", cmd], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        return 124, out, err + "\n[replay_smoke] 命令超过 %d 秒,已结束" % timeout


class LogCursor:
    """记住 mock 日志 / 访问日志读到哪,取「这条命令期间新增的部分」。"""

    def __init__(self, path: Path):
        self.path, self.offset = path, path.stat().st_size if path.exists() else 0

    def take(self) -> str:
        if not self.path.exists():
            return ""
        with self.path.open("rb") as fh:
            fh.seek(self.offset)
            data = fh.read()
        self.offset += len(data)
        return data.decode("utf-8", errors="replace")


def source_notes(cmd: str) -> tuple[str, ...]:
    """判分时这条输出算不算数字出处(判分库 _script_head 预判);不算就记一条提示(按原样的命令,date 还没展开)。"""
    problem = rk_lib.source_problem(cmd)
    return ("输出不算有效回包(回答里的数字不能以它为出处):%s" % problem,) if problem else ()


def run_step(step: Step, values: dict[str, str], ctx: dict) -> tuple[Result, str]:
    """跑一条:展开 → 执行 → 收集输出与这段时间的中间件调用 / mock 告警。返回 (结果, 合并输出)。"""
    try:
        filled = fill(step.cmd, values)
        shown_now = dt.datetime.now(SHANGHAI) + dt.timedelta(seconds=ctx.get("offset", 0.0))
        cmd = localize(expand_dates(filled, shown_now))
    except SmokeError as exc:
        res = Result(step.label, step.cmd, -1, step.expect, 0.0, 0.0, 0, (), (), ("没法执行:%s" % exc,))
        return res, ""
    started = time.time()
    rc, out, err = execute(cmd, ctx["env"], ctx["work"], ctx["timeout"])
    seconds = time.time() - started
    time.sleep(0.1)  # 让 mock 把最后一次调用的访问日志写完
    calls, failed = summarize_calls(ctx["access"].take())
    warnings = tuple(line for line in ctx["mocklog"].take().splitlines() if MOCK_ANOMALY.search(line))
    found, notes = scan(out + "\n" + err)
    if ctx.get("window") is not None:
        bad, hints = smoke_window.check(out, ctx["window"], shown_now.replace(tzinfo=None))
        found, notes = found + bad, notes + hints
    notes += source_notes(filled)
    res = Result(step.label, cmd, rc, step.expect, round(seconds, 2), round(started - ctx["anchor"], 1),
                 calls, failed, warnings, found + side_anomalies(failed, warnings), notes)
    save_record(ctx["work"], res, out, err)
    return res, out + "\n" + err


def save_record(work: Path, res: Result, out: str, err: str) -> None:
    head = ["# 命令(展开后)", res.cmd, "",
            "# 退出码 %d(预期 %d),耗时 %.2f 秒,开始于场景时刻 T%+.1fs" % (res.rc, res.expect, res.seconds, res.scene_t),
            "# 中间件调用 %d 次,失败 %d 次" % (res.calls, len(res.failed_calls))]
    head += ["#   失败:%s" % f for f in res.failed_calls] + ["# mock 告警:%s" % w for w in res.mock_warnings]
    head += ["# 异常:%s" % "、".join(res.anomalies) if res.anomalies else "# 异常:无"]
    head += ["# 提示(不算失败):%s" % "、".join(res.notes)] if res.notes else []
    head += ["", "## stdout", out, "## stderr", err]
    (work / ("%s.txt" % res.label)).write_text("\n".join(head), encoding="utf-8")


def run_all(steps: list[Step], ctx: dict) -> tuple[list[Result], str]:
    results, outputs, values = [], [], {}
    for step in steps:
        res, output = run_step(step, values, ctx)
        if res.rc == 0:
            values.update(oracle_run.bindings(output))
        results.append(res)
        outputs.append(output)
        flag = "通过" if res.ok else "失败"
        tail = ("  ← " + "、".join(res.anomalies)) if res.anomalies else ""
        tail += ("  (提示:%s)" % "、".join(res.notes)) if res.notes else ""
        print("[%s] %s %6.2fs 调用 %2d 次  %s%s" % (res.label, flag, res.seconds, res.calls, short(res.cmd), tail),
              flush=True)
        if res.rc != res.expect and res.rc != -1:
            print("       退出码 %d(预期 %d),见 %s" % (res.rc, res.expect, ctx["work"] / ("%s.txt" % res.label)))
    return results, "\n".join(outputs)


# ---------------------------------------------------------------- 入口

def resolve_scene(name: str) -> Path:
    path = Path(name)
    scene = path.resolve() if path.is_dir() else SCENARIOS / name
    if not (scene / "world.yaml").is_file():
        raise SmokeError("找不到场景 %s(要有 world.yaml;可写题号如 SQL-3 或目录路径)" % name)
    return scene


def load_commands(scene: Path, opts: argparse.Namespace) -> list[str]:
    raw: list[str] = []
    solve, note = smoke_inspect.oracle_solve(scene, opts.variant)
    if note and not opts.no_oracle:
        print("提示:%s" % note, flush=True)
    if solve.is_file() and not opts.no_oracle:
        raw += oracle_run.commands(solve)
    for extra_file in opts.extra_file:
        raw += oracle_run.commands(Path(extra_file))
    raw += [c.strip() for c in opts.extra if c.strip()]
    if not raw:
        raise SmokeError("没有要跑的命令:场景没有 oracle/solve.sh,也没给 --extra / --extra-file")
    return raw


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="回放冒烟:本机起回放 mock,照技能真实入口跑标准解与追加命令")
    ap.add_argument("scene", help="场景:题号(scenarios/ 下的目录名,如 SQL-3)或目录路径")
    ap.add_argument("--base", default=str(SCENARIOS / "_base"), help="统一环境目录(默认 scenarios/_base)")
    ap.add_argument("--extra", action="append", default=[], metavar="命令", help="追加一条命令(可重复,写法同 solve.sh)")
    ap.add_argument("--extra-file", action="append", default=[], metavar="文件", help="追加一个命令文件(写法同 solve.sh)")
    ap.add_argument("--no-oracle", action="store_true", help="不跑场景的 oracle/solve.sh")
    ap.add_argument("--variant", default="", choices=("",) + smoke_inspect.VARIANTS,
                    help="巡检题的变体(L0:报文只留 instance,标准解用 oracle-L0/)")
    ap.add_argument("--mock-flags", default=None, help="传给 mock 的额外参数(默认取 gates.yaml 的 mock.flags,再不然 --bank-like)")
    ap.add_argument("--wl-db", default=None, metavar="文件", help="用现成的白名单 sqlite(默认按本版 registry 现生成)")
    ap.add_argument("--wl-drop", default="", metavar="模式", help="从白名单删掉的脚本(逗号分隔的 fnmatch,同 EVAL_WL_DROP)")
    ap.add_argument("--expect", action="append", default=[], metavar="正则", help="全部输出里必须匹配到(可重复)")
    ap.add_argument("--timeout", type=int, default=600, help="每条命令的超时秒数")
    ap.add_argument("--fault-window", default=None, metavar="起,止",
                    help="故障时段(剧本时刻写法,如 'D-1 15:08:00,D-1 15:21:00';止留空 = 仍在持续),"
                         "覆盖世界剧本的 fault_window;都没有就不核对首诊评估时段")
    ap.add_argument("--out", default=None, metavar="目录", help="输出目录(默认新建临时目录)")
    return ap.parse_args(argv)


def report(results: list[Result], output: str, expects: list[str], work: Path, inspect: dict | None = None) -> int:
    missing = [p for p in expects if not re.search(p, output)]
    bad = [r for r in results if not r.ok]
    summary = {"results": [asdict(r) for r in results], "expect_missing": missing, "work": str(work),
               **({"inspect": inspect} if inspect else {})}
    (work / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for pattern in missing:
        print("没匹配到 --expect %r" % pattern)
    noted = sum(1 for r in results if r.notes)
    print("%s:%d 条命令,%d 条有问题%s;明细在 %s" % ("冒烟通过" if not bad and not missing else "冒烟没通过",
                                             len(results), len(bad),
                                             (",%d 条带提示(不算失败)" % noted) if noted else "", work))
    return 0 if not bad and not missing else 1


def setup(opts: argparse.Namespace) -> tuple[Path, Path, list[Step]]:
    if any(ch.isspace() for ch in str(SKILLS)):
        raise SmokeError("仓库路径里有空白字符,技能路径替换后会被 shell 拆开:%s" % SKILLS)
    scene, base = resolve_scene(opts.scene), Path(opts.base).resolve()
    if not (base / "world.yaml").is_file():
        raise SmokeError("统一环境目录 %s 里没有 world.yaml" % base)
    problem = smoke_inspect.variant_problem(scene, opts.variant)
    if problem:
        raise SmokeError(problem)
    return scene, base, plan(load_commands(scene, opts))


def inspect_env(env: dict[str, str], work: Path, scene: Path, variant: str) -> dict[str, str]:
    """巡检题:注入会话环境(mock 已写好锚点,报文按它渲染);诊断题原样返回。"""
    if not smoke_inspect.is_inspect(scene):
        return env
    try:
        merged, line = smoke_inspect.prepare(env, work, scene, variant, work / "anchor.json")
    except (OSError, ValueError) as exc:
        raise SmokeError("巡检会话环境没准备好:%s" % exc) from None
    print(line, flush=True)
    return merged


def inspect_summary(env: dict[str, str]) -> dict | None:
    """summary.json 里记下巡检会话(会话号、标题、创建时刻、工作目录、发出的报文);诊断题返回 None。"""
    keys = {"session_id": "INSPECT_SESSION_ID", "title": "INSPECT_SESSION_TITLE", "created_ms": "INSPECT_SESSION_CREATED_MS",
            "work": "INSPECT_WORK", "trigger": "INSPECT_TRIGGER_TEXT"}
    return {k: env[v] for k, v in keys.items() if v in env} if env.get("INSPECT_SESSION_ID") else None


def fault_window(scene: Path, base: Path, given: str | None, mock: Mock) -> smoke_window.Window | None:
    """要核对的故障时段(显示钟点):--fault-window 优先,其次世界剧本的 fault_window;都没有给 None。"""
    try:
        spec = smoke_window.from_cli(given) if given else smoke_window.registered(scene)
        if spec is None:
            return None
        shown_t = dt.datetime.strptime(mock.anchor_local, "%Y-%m-%d %H:%M:%S")
        return smoke_window.resolve(spec, smoke_window.question_clock(scene, base), shown_t, AGENT)
    except (smoke_window.WindowError, ValueError) as exc:
        raise SmokeError(str(exc)) from None


def main(argv: list[str] | None = None) -> int:
    opts = parse_args(argv)
    try:
        scene, base, steps = setup(opts)
    except (SmokeError, ValueError) as exc:
        print("replay_smoke:%s" % exc, file=sys.stderr)
        return 2
    work = prepare_work(opts.out, scene.name)
    env = clean_env(work, secrets.token_hex(16))
    mock = None
    try:
        db = build_whitelist(work, env, opts.wl_db, opts.wl_drop)
        port = free_port()
        flags = mock_flags(scene, opts.mock_flags)
        mock = start_mock(mock_argv(scene, base, work, db, port, flags), work, env, port)
        write_config(work / "gsdb_home", mock.port)
        print("场景 %s:T = %s(东八区),mock PID %d 端口 %d,参数 %s;输出目录 %s" % (
            scene.name, mock.anchor_local, mock.proc.pid, mock.port, flags or "(无)", work), flush=True)
        window = fault_window(scene, base, opts.fault_window, mock)
        print("故障时段(显示钟点):%s,首诊评估时段要与它有交集" % window.text() if window
              else "没登记故障时段(fault_window),不核对首诊评估时段", flush=True)
        ctx = {"env": inspect_env(env, work, scene, opts.variant), "work": work, "timeout": opts.timeout,
               "anchor": mock.anchor_epoch,
               "offset": mock.display_offset, "window": window,
               "access": LogCursor(work / "access.jsonl"), "mocklog": LogCursor(work / "mock.log")}
        results, output = run_all(steps, ctx)
    except SmokeError as exc:
        print("replay_smoke:%s" % exc, file=sys.stderr)
        return 2
    finally:
        if mock is not None:
            stop_mock(mock.proc)
    return report(results, output, opts.expect, work, inspect_summary(ctx["env"]))


if __name__ == "__main__":
    raise SystemExit(main())
