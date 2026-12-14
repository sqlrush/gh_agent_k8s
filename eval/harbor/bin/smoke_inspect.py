"""bin/replay_smoke.py 的巡检题部分(场景目录有 trigger.json,v1.7.0):会话环境、L0 变体、标准解目录。

巡检编排 inspect.py 要插件 inspect-turn.js 注入的会话环境,工作目录默认 /var/lib/gsdb/inspect(Mac 上写不了)。冒烟照
标准解模式(lib/gsdb_inspect_oracle.py;被测容器里 bin/oracle_run.py --inspect 用同一套)合成一个会话、注入会话环境:

  INSPECT_WORK                <输出目录>/inspect-work(每次冒烟先清空:巡检按实例加租约,上一次没放的租约会让这次 busy)
  INSPECT_SESSION_ID          ses_oracle_<12 位十六进制>
  INSPECT_SESSION_TITLE       报文的 ref(同发题时的 --title)
  INSPECT_SESSION_CREATED_MS  mock 就绪后的此刻
  INSPECT_TRIGGER_TEXT        按 mock 写的锚点渲染后的报文(--variant L0:只留 instance);inspect.py start 以它为准,
                              solve.sh 里 heredoc 写的报文只是照抄的写法(与插件一致)

外面(环境变量)传了的就用外面的,不覆盖;外面传了 INSPECT_WORK 时也不清空它。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from runpy import run_path

import scene_inspect  # noqa: E402  同目录:变体报文、标准解目录(scene_task.py 也用这一份)

HARBOR = Path(__file__).resolve().parents[1]
ORACLE_LIB = HARBOR / "lib" / "gsdb_inspect_oracle.py"
WORK_SUB = "inspect-work"
VARIANTS = scene_inspect.VARIANTS


def is_inspect(scene: Path) -> bool:
    return (scene / scene_inspect.TRIGGER_FILE).is_file()


def starts_inspection(raw: list[str]) -> bool:
    """命令里有 inspect.py start:它自己登录、回执里给 {session},冒烟不用再补一条 login。"""
    return any(scene_inspect.INSPECT_START.search(item) for item in raw)


def variant_problem(scene: Path, variant: str) -> str:
    """--variant 用错了的原因;没问题返回空串。"""
    if variant and not is_inspect(scene):
        return "--variant 只给巡检题(场景目录有 trigger.json)用,%s 是诊断题" % scene.name
    return ""


def oracle_solve(scene: Path, variant: str = "") -> tuple[Path, str]:
    """(标准解 solve.sh, 提示)。变体优先用 oracle-<变体>/,没有就用 oracle/ 并给一句提示(同 scene_task 生成题目)。"""
    source = scene_inspect.oracle_source(scene, variant)
    note = ""
    if variant and source.name == "oracle":
        note = "场景没有 %s/,标准解照搬 oracle/(与生成的 H-%s-%s 一致)" % (
            scene_inspect.VARIANT_ORACLE.format(variant=variant), scene.name, variant)
    return source / "solve.sh", note


def trigger_template(scene: Path, variant: str = "") -> str:
    text = (scene / scene_inspect.TRIGGER_FILE).read_text(encoding="utf-8")
    return scene_inspect.variant_trigger(text, variant) if variant else text


def prepare(env: dict[str, str], work: Path, scene: Path, variant: str, anchor: Path) -> tuple[dict[str, str], str]:
    """注入会话环境后的环境(新字典)与一行说明。报文渲染不了、会话号不合法抛 ValueError。"""
    oracle = run_path(str(ORACLE_LIB))
    sent = oracle["render_trigger"](trigger_template(scene, variant), anchor)
    own_work = not env.get(oracle["ENV_WORK"])
    if own_work:
        _fresh(work / WORK_SUB)
    merged = oracle["session_env"](env, oracle["new_session"](oracle["trigger_title"](sent)), sent, str(work / WORK_SUB))
    session = oracle["session_of"](merged)
    line = "巡检会话 %s(标题 %r),工作目录 %s%s;报文 %s" % (
        session.id, session.title, merged[oracle["ENV_WORK"]], "" if own_work else "(外面传的)",
        re.sub(r"\s+", " ", merged[oracle["ENV_TRIGGER"]]).strip()[:160])
    return merged, line


def _fresh(path: Path) -> None:
    """冒烟自己的工作目录(输出目录下的 inspect-work)每次清空重建。"""
    if path.is_symlink() or path.is_file():
        raise ValueError("%s 不是目录,不动它;换个 --out" % path)
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
