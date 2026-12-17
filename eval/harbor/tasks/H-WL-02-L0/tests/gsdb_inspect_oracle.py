"""巡检题(v1.7.0)的标准解模式:没有 opencode 会话时,标准解尽量走真实路径(bin/oracle_run.py --inspect 用)。

真实发题(env/inspect-run.sh)里,会话由 opencode serve 建,插件 inspect-turn.js 给每条 bash 注入会话环境,落盘守护进程
inspect-archiver 在会话结束后把最后一条回复连同工作目录写进 /nas/inspect。标准解(oracle_check 零费用自检)没有 opencode:

  1. 合成会话:ID 形如 ses_oracle_<12 位十六进制>(满足落盘守护进程与工作目录对会话 ID 的要求),标题取报文的 ref
     (同 inspect-run.sh 的 --title),创建时刻取开跑时刻;
  2. 会话环境:照插件 shell.env 注入 INSPECT_SESSION_ID / INSPECT_SESSION_TITLE / INSPECT_SESSION_CREATED_MS /
     INSPECT_TRIGGER_TEXT(渲染后的报文),另给 INSPECT_WORK(同 inspect-run.sh 的默认值)。环境里已有的非空值不覆盖。
     标准解里的 inspect.py start / check / record / render 因此与真实会话一样读写 $INSPECT_WORK/<会话 ID>/(status.json 等);
  3. 落盘:按文件加载被测镜像里的落盘守护进程(/opt/agent/inspect_archiver.py),opencode 客户端换成只认这一个合成会话的
     替身 OracleClient(用户一轮 = 渲染后的报文,助手一轮 = 标准回答),调它的 Archiver.archive —— 取回复、组 report.json、
     校验、原子发布到 $INSPECT_NAS 都是产品原样的代码,只有 opencode 接口是替身;
  4. 发题记录:同 inspect-run.sh 写 inspect-trigger.json 与 inspect-run.json,后者多记 mode=oracle 与落盘结局。

判分(lib/gsdb_rk_inspect.py)按 is_oracle_run 认标准解模式:天生要真实 opencode 会话的部分(零反问的提问工具、
report.md 与最终回答逐字相同)标「标准解模式不判」(SKIP_MARK),写进理由、报告里看得到;其余照常判。
bin/replay_smoke.py(技能冒烟,不起 docker)用同一套合成会话与会话环境(第 1、2 步),不落盘。

只用标准库;本文件经 bin/sync_lib.sh 同步进各题 tests/(rewardkit 会导入 tests/ 下的每个 .py),没有导入期副作用。
"""
from __future__ import annotations

import importlib.util
import re
import secrets
import sys
import time
from pathlib import Path
from runpy import run_path
from typing import Any, Callable, Mapping, NamedTuple

ORACLE_MODE = "oracle"                 # 轨迹的智能体名(bin/oracle_run.py)与 inspect-run.json 的 mode
SKIP_MARK = "标准解模式不判"            # 判分理由里的标记;bin/oracle_check.sh 按它把该项单列出来
SESSION_PREFIX = "ses_oracle_"
SESSION_ID = re.compile(r"^ses[A-Za-z0-9_-]{1,80}$")   # 落盘守护进程认的会话 ID(工作目录要求 4~128 位,这里更严)
INSPECTOR = "inspector"
DEFAULT_HOME = "/var/lib/gsdb"         # 同 env/inspect-run.sh:INSPECT_HOME 默认值,工作目录默认 $INSPECT_HOME/inspect
ENV_ARCHIVER = "EVAL_INSPECT_ARCHIVER"
ARCHIVER_CANDIDATES = ("/opt/agent/inspect_archiver.py",)
ORACLE_PROVIDER = ORACLE_MODEL = "oracle"
# 插件 inspect-turn.js 的 shell.env 注入的四个变量,加上工作目录
ENV_WORK, ENV_ID, ENV_TITLE, ENV_CREATED, ENV_TRIGGER = (
    "INSPECT_WORK", "INSPECT_SESSION_ID", "INSPECT_SESSION_TITLE", "INSPECT_SESSION_CREATED_MS", "INSPECT_TRIGGER_TEXT")


class Session(NamedTuple):
    id: str
    title: str
    created_ms: int


# ---------------------------------------------------------------- 合成会话与会话环境
def new_session(title: str = "", now_ms: int | None = None, token: str | None = None) -> Session:
    sid = SESSION_PREFIX + (secrets.token_hex(6) if token is None else token)
    if not SESSION_ID.match(sid):
        raise ValueError("合成会话 ID 不合法:%r" % sid)
    created = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return Session(sid, str(title or "").strip(), created)


def default_work(env: Mapping[str, str]) -> str:
    """工作目录:INSPECT_WORK,否则 $INSPECT_HOME/inspect(INSPECT_HOME 默认 /var/lib/gsdb),同 env/inspect-run.sh。"""
    return env.get(ENV_WORK) or str(Path(env.get("INSPECT_HOME") or DEFAULT_HOME) / "inspect")


def session_env(env: Mapping[str, str], session: Session, trigger_text: str, work: str = "") -> dict[str, str]:
    """注入会话环境后的完整环境(新字典);env 里已有的非空值不覆盖(从外面传了就用外面的)。"""
    wanted = {ENV_WORK: work or default_work(env), ENV_ID: session.id, ENV_TITLE: session.title,
              ENV_CREATED: str(session.created_ms), ENV_TRIGGER: trigger_text}
    return {**env, **{k: v for k, v in wanted.items() if not env.get(k)}}


def session_of(env: Mapping[str, str]) -> Session:
    """环境里实际生效的会话(外面传进来的优先):落盘与发题记录都按它,与 inspect.py 看到的一致。"""
    sid = str(env.get(ENV_ID) or "")
    if not SESSION_ID.match(sid):
        raise ValueError("INSPECT_SESSION_ID=%r 不是落盘守护进程认的会话 ID(ses 开头,字母数字 _ -)" % sid)
    try:
        created = int(str(env.get(ENV_CREATED) or "").strip())
    except ValueError as exc:
        raise ValueError("INSPECT_SESSION_CREATED_MS 不是毫秒整数:%r" % env.get(ENV_CREATED)) from exc
    return Session(sid, str(env.get(ENV_TITLE) or ""), created)


# ---------------------------------------------------------------- 触发报文
def _sibling(name: str) -> dict:
    return run_path(str(Path(__file__).with_name(name)))


def render_trigger(template: str, anchor: Path | None = None) -> str:
    """报文模板 → 发出的报文(按回放锚点渲染 {{T-10m}} / {{D0}},同 inspect-run.sh 第 1 步)。写错抛 ValueError。"""
    trigger, scene_time = _sibling("gsdb_inspect_trigger.py"), _sibling("gsdb_scene_time.py")
    return trigger["render"](template, scene_time["load_anchor"](anchor or scene_time["ANCHOR_FILE"]))


def trigger_title(sent: str) -> str:
    """会话标题 = 报文的 ref(没有就空),同 inspect-run.sh 的 --title。"""
    trigger = _sibling("gsdb_inspect_trigger.py")
    return trigger["session_title"](trigger["parse_trigger"](sent))


# ---------------------------------------------------------------- 落盘:产品的落盘守护进程 + opencode 替身
def session_record(session: Session) -> dict:
    """GET /session/{id} 的形状:inspector 建的根会话。"""
    return {"id": session.id, "title": session.title, "agent": INSPECTOR,
            "time": {"created": session.created_ms, "updated": session.created_ms}}


def messages_of(session: Session, sent: str, answer: str, finished_ms: int) -> list[dict]:
    """GET /session/{id}/message 的形状:用户一轮是发出的报文,助手一轮是标准回答(已完成、正常结束)。"""
    user = {"info": {"id": "msg_oracle_user", "sessionID": session.id, "role": "user", "agent": INSPECTOR,
                     "time": {"created": session.created_ms}},
            "parts": [{"type": "text", "text": sent}]}
    reply = {"info": {"id": "msg_oracle_reply", "sessionID": session.id, "role": "assistant", "agent": INSPECTOR,
                      "providerID": ORACLE_PROVIDER, "modelID": ORACLE_MODEL, "finish": "stop",
                      "time": {"created": session.created_ms, "completed": finished_ms}},
             "parts": [{"type": "text", "text": answer}]}
    return [user, reply]


class OracleClient:
    """落盘守护进程的 opencode 客户端替身(inspectlib/ocapi.Client 的同名方法):只认这一个合成会话,只读,不连网络。"""

    def __init__(self, session: Mapping[str, Any], messages: list[Mapping[str, Any]]):
        self._session = dict(session)
        self._messages = tuple(dict(m) for m in messages)

    def _mine(self, session_id: str) -> bool:
        return session_id == self._session["id"]

    def session(self, session_id: str) -> dict | None:
        return dict(self._session) if self._mine(session_id) else None

    def messages(self, session_id: str) -> list[dict] | None:
        return [dict(m) for m in self._messages] if self._mine(session_id) else None

    def sessions(self) -> list[dict]:
        return [dict(self._session)]

    def busy(self) -> dict:
        return {}

    def health(self) -> bool:
        return True

    def abort(self, session_id: str) -> bool:
        return False            # 合成会话已经答完,没有可中止的

    def delete(self, session_id: str) -> bool:
        return False

    def events(self, read_timeout: float = 0.0):
        return iter(())


def archiver_path(env: Mapping[str, str]) -> Path:
    for cand in (env.get(ENV_ARCHIVER, ""), *ARCHIVER_CANDIDATES):
        if cand and Path(cand).is_file():
            return Path(cand)
    raise FileNotFoundError("找不到落盘守护进程 inspect_archiver.py(%s;可用 %s 指定)"
                            % (" / ".join(ARCHIVER_CANDIDATES), ENV_ARCHIVER))


def load_archiver(path: Path):
    """按文件加载落盘守护进程:它的目录(inspectlib/ 所在)只在加载期间放进 sys.path,加载完还原。"""
    saved = list(sys.path)
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location("_eval_inspect_archiver", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod            # dataclass 要能按模块名找到自己
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


def _stderr(message: str) -> None:
    print("inspect-oracle: %s" % message, file=sys.stderr, flush=True)


def archive(session: Session, sent: str, answer: str, env: Mapping[str, str], *, finished_ms: int | None = None,
            archiver: Path | None = None, log: Callable[[str], None] = _stderr) -> dict:
    """标准回答落盘 → 产品 Archiver.archive 的结果 {"ok", "state", "folder"?, "fallback"?, "error"?}。
    加载不了落盘守护进程、设置不对时也返回 ok=False 与原因(不抛),由调用方写进发题记录。"""
    finished = int(time.time() * 1000) if finished_ms is None else int(finished_ms)
    client = OracleClient(session_record(session), messages_of(session, sent, answer, finished))
    try:
        mod = load_archiver(archiver or archiver_path(env))
        settings = mod.settings_from(env)
        for directory in (settings.state, settings.work):
            directory.mkdir(parents=True, exist_ok=True)
        return mod.Archiver(settings, client, log=log, env=env).archive(session.id, "idle")
    except (OSError, ImportError, SyntaxError, ValueError, AttributeError, RuntimeError) as exc:
        return {"ok": False, "error": "落盘守护进程没跑成:%s: %s" % (type(exc).__name__, exc)}


def run_record(session: Session, work: str, result: Mapping[str, Any]) -> dict:
    """inspect-run.json 的内容:字段同 inspect-run.sh,另记 mode=oracle 与落盘结局。"""
    return {"session_id": session.id, "folder": str(result.get("folder") or ""), "opencode_rc": 0, "work": work,
            "settle": ORACLE_MODE, "appended": 0, "mode": ORACLE_MODE,
            "archive_state": str(result.get("state") or ""), "archive_error": str(result.get("error") or "")}


# ---------------------------------------------------------------- 判分侧
def is_oracle_run(traj: Any, record: Any) -> bool:
    """标准解模式:轨迹的智能体名是 oracle(bin/oracle_run.py 写的;Harbor 转出的真实轨迹不会是它)
    且 inspect-run.json 的 mode 是 oracle。两样都要,单靠容器里能写的 inspect-run.json 不算。"""
    agent = traj.get("agent") if isinstance(traj, dict) else None
    name = agent.get("name") if isinstance(agent, dict) else ""
    return name == ORACLE_MODE and isinstance(record, dict) and record.get("mode") == ORACLE_MODE
