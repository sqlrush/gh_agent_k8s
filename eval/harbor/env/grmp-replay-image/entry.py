"""GRMP 回放 mock:按场景剧本回放一个出了故障的 GaussDB 三实例现场(主库 + 两台备库),接口与生产 GRMP 相同。

    docker run --rm -p 8080:8080 <镜像> LCK-3     起 LCK-3 的现场:提问时刻 T = 启动那一刻,显示钟点对齐题面
    docker run --rm <镜像> list                   列出全部题号与题面
    docker run --rm <镜像> show LCK-3             打印一道题的题面
    docker run --rm <镜像> selfcheck [题号 …]     一致性检查(T、T+90s、T+300s 各跑一遍全部脚本;默认全部题)

环境变量(都可以不设):
  GRMP_AUTH_TOKEN      令牌(请求头 auth,不带 Bearer);不设则每次启动随机生成一个并打印
  GRMP_PATH_PREFIX     接口路径前缀,默认 /example/grmp/diagnostic/agent
  GRMP_PORT            容器内监听端口,默认 8080
  GRMP_SCENE_CLOCK     question(默认):显示钟点 = 当天的题面钟点(偏移取整到 15 分钟);real:显示真实钟点
  GRMP_SHARE_DIR       锚点 replay-anchor.json、访问日志 grmp-access.jsonl、可写脚本清单 grmp-writable.json
                       写到这里,默认 /var/lib/grmp-replay(要留存就挂卷)
  GRMP_WL_DROP         逗号分隔的脚本名模式(fnmatch),从白名单里删掉(模拟现场没导入的脚本);管控 API 条目(名字都以
                       api. 开头)同样按名字删:api.* 一次去掉全部(模拟现场 GRMP 没导入管控 API 登记,即未开通)
  GRMP_ADVERTISE_HOST  打印连接信息时写的地址,默认 127.0.0.1
管控 API(v1.7.0,白名单里 script_type = API 的条目,按剧本回放平台数据)的开关,同样都可以不设:
  GRMP_PROJECT_ID      拼进平台请求路径的项目 ID(32 位小写十六进制);不设按剧本种子生成
  GRMP_API_FIXTURES    静态响应目录(<目录>/<api 名>.json,要挂进容器);目录里没有的接口照常按剧本回放
  GRMP_FAIL_API        逗号分隔的 API 名模式(fnmatch,如 api.tpops.*),命中的回平台报错
  GRMP_FAIL_API_STATUS 上面那种平台报错的状态码,400–599,默认 503
  GRMP_FAIL_API_CODE   平台报错的 error_code;不设按状态码取华为云错误码表里的写法
  GRMP_FAIL_API_MSG    平台报错的 error_msg;不设按状态码取默认
                       (平台答复「本环境未开通」:GRMP_FAIL_API=api.* GRMP_FAIL_API_STATUS=501 GRMP_FAIL_API_MSG=本环境未开通)
  GRMP_API_LATENCY     每次管控 API 调用加的时延(秒,测客户端超时;到登记的 timeout_s 回超时)
"""
from __future__ import annotations

import concurrent.futures
import fnmatch
import glob
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent
WORK = Path("/tmp/grmp-replay")
ENGINE = ROOT / "engine"
SCENES = ROOT / "scenes"
BASE = SCENES / "_base"
DEFAULT_PREFIX = "/example/grmp/diagnostic/agent"
WRITABLE_SQL = ("SELECT c.script_name FROM script_config c LEFT JOIN script_local l ON l.script_name = c.script_name "
                "WHERE c.is_valid = 1 AND COALESCE(l.readonly, 1) = 0 ORDER BY c.script_name")
READY_TIMEOUT_S = 90.0
# 管控 API 开关:环境变量 → grmp_mock 参数(GRMP_FAIL_API 是模式列表,另外处理)
API_ENV_FLAGS = (("GRMP_PROJECT_ID", "--project-id"), ("GRMP_API_FIXTURES", "--api-fixtures"),
                 ("GRMP_FAIL_API_STATUS", "--fail-api-status"), ("GRMP_FAIL_API_CODE", "--fail-api-code"),
                 ("GRMP_FAIL_API_MSG", "--fail-api-msg"), ("GRMP_API_LATENCY", "--api-latency"))
FAIL_STATUS_RANGE = (400, 599)
API_COUNT_SQL = "SELECT count(*) FROM script_config WHERE upper(script_type) = 'API' AND is_valid = 1"


class UsageError(ValueError):
    """命令行或环境变量写得不对。"""


def env(name: str, default: str) -> str:
    return (os.environ.get(name) or "").strip() or default


# -- 题目 ---------------------------------------------------------------------------------------

def scene_ids() -> List[str]:
    return sorted(p.name for p in SCENES.iterdir() if p.is_dir() and not p.name.startswith("_"))


def resolve_id(arg: str) -> str:
    """题号不分大小写,H-LCK-3 / lck-3 都认。"""
    want = arg.strip().upper()
    want = want[2:] if want.startswith("H-") else want
    for tid in scene_ids():
        if tid.upper() == want:
            return tid
    raise UsageError("没有题目 %s;可选:%s" % (arg, " ".join(scene_ids())))


def question(tid: str) -> str:
    return (SCENES / tid / "question.md").read_text(encoding="utf-8").strip()


def cmd_list() -> int:
    ids = scene_ids()
    print("共 %d 道题(docker run --rm -p 8080:8080 <镜像> <题号> 起现场;show <题号> 看完整题面)\n" % len(ids))
    for tid in ids:
        first = question(tid).split("\n\n")[0].replace("\n", " ")
        print("%-6s %s" % (tid, first))
    return 0


def cmd_show(tid: str) -> int:
    print("%s\n\n%s" % (tid, question(tid)))
    return 0


# -- 一致性检查 ---------------------------------------------------------------------------------

def _check_one(tid: str) -> Tuple[str, int, str]:
    cmd = [sys.executable, "-m", "grmp_middleware.grmp_mock.replay.check",
           "--world", str(SCENES / tid), "--base", str(BASE)]
    proc = subprocess.run(cmd, cwd=str(ENGINE), capture_output=True, text=True)
    return tid, proc.returncode, (proc.stdout + proc.stderr).strip()


def cmd_selfcheck(ids: Sequence[str]) -> int:
    workers = max(1, min(len(ids), os.cpu_count() or 2))
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for tid, rc, text in pool.map(_check_one, ids):
            print(text, flush=True)
            if rc != 0:
                failed.append(tid)
    print("一致性检查:%d 道题,%s" % (len(ids), "全部通过" if not failed else "有发现:" + " ".join(failed)))
    return 1 if failed else 0


# -- 起现场 -------------------------------------------------------------------------------------

def prepare_whitelist(work: Path, share: Path) -> Tuple[Path, List[str]]:
    """白名单副本(按 GRMP_WL_DROP 删脚本),可写脚本清单写到共享目录。返回 (副本路径, 删掉的脚本)。"""
    dbs = sorted(glob.glob(str(ROOT / "wl" / "*.db")))
    if len(dbs) != 1:
        raise UsageError("镜像里的白名单应当恰好一份,实际 %d 份" % len(dbs))
    wl = work / "wl.db"
    shutil.copyfile(dbs[0], wl)
    drop = patterns(env("GRMP_WL_DROP", ""))
    con = sqlite3.connect(str(wl))
    try:
        names = [r[0] for r in con.execute("SELECT script_name FROM script_config")]
        dropped = sorted(n for n in names if any(fnmatch.fnmatchcase(n, p) for p in drop))
        for name in dropped:
            con.execute("DELETE FROM script_config WHERE script_name = ?", (name,))
            con.execute("DELETE FROM script_local WHERE script_name = ?", (name,))
        con.commit()
        writable = [r[0] for r in con.execute(WRITABLE_SQL)]
    finally:
        con.close()
    payload = {"wl": Path(dbs[0]).stem, "writable": writable, "dropped": dropped}
    (share / "grmp-writable.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return wl, dropped


def patterns(text: str) -> List[str]:
    return [p.strip() for p in text.split(",") if p.strip()]


def _check_api_numbers() -> None:
    status, latency = env("GRMP_FAIL_API_STATUS", ""), env("GRMP_API_LATENCY", "")
    try:
        bad_status = bool(status) and not FAIL_STATUS_RANGE[0] <= int(status) <= FAIL_STATUS_RANGE[1]
        bad_latency = bool(latency) and float(latency) < 0
    except ValueError as exc:
        raise UsageError("GRMP_FAIL_API_STATUS 要是整数、GRMP_API_LATENCY 要是秒数:%s" % exc) from exc
    if bad_status:
        raise UsageError("GRMP_FAIL_API_STATUS 只认 %d–%d" % FAIL_STATUS_RANGE)
    if bad_latency:
        raise UsageError("GRMP_API_LATENCY 不能是负数")


def api_flags() -> Tuple[str, ...]:
    """管控 API 的开关(环境变量 → grmp_mock 参数)。数值在这里查;项目 ID、静态响应目录由 mock 查,不对就起不来并说明原因。"""
    _check_api_numbers()
    out: List[str] = []
    for name, flag in API_ENV_FLAGS:
        value = env(name, "")
        if value:
            out += [flag, value]
    for pattern in patterns(env("GRMP_FAIL_API", "")):
        out += ["--fail-api", pattern]
    return tuple(out)


def api_count(wl: Path) -> int:
    """白名单里有效的管控 API 条目数(GRMP_WL_DROP=api.* 之后是 0)。"""
    con = sqlite3.connect(str(wl))
    try:
        return int(con.execute(API_COUNT_SQL).fetchone()[0])
    finally:
        con.close()


def run_settings() -> dict:
    prefix = env("GRMP_PATH_PREFIX", DEFAULT_PREFIX).rstrip("/")
    if not prefix.startswith("/") or any(c.isspace() for c in prefix):
        raise UsageError("GRMP_PATH_PREFIX=%r 要以 / 开头、不带空白(只写路径)" % prefix)
    clock = env("GRMP_SCENE_CLOCK", "question")
    if clock not in ("question", "real"):
        raise UsageError("GRMP_SCENE_CLOCK 只认 question / real")
    try:
        port = int(env("GRMP_PORT", "8080"))
    except ValueError as exc:
        raise UsageError("GRMP_PORT 要是端口号") from exc
    given = os.environ.get("GRMP_AUTH_TOKEN", "").strip()
    return {"prefix": prefix, "clock": clock, "port": port, "token": given or secrets.token_hex(16),
            "token_given": bool(given), "share": Path(env("GRMP_SHARE_DIR", "/var/lib/grmp-replay")),
            "host": env("GRMP_ADVERTISE_HOST", "127.0.0.1"), "api_flags": api_flags()}


def mock_command(tid: str, cfg: dict, wl: Path) -> List[str]:
    share = cfg["share"]
    return [sys.executable, "-u", "-m", "grmp_middleware.grmp_mock", "--backend", "replay",
            "--world", str(SCENES / tid), "--world-base", str(BASE),
            "--anchor-file", str(share / "replay-anchor.json"), "--scene-clock", cfg["clock"],
            "--bind", "0.0.0.0", "--port", str(cfg["port"]), "--db", str(wl),
            "--access-log", str(share / "grmp-access.jsonl"), "--access-log-params", "--bank-like"] + list(cfg["api_flags"])


def wait_ready(child: subprocess.Popen, port: int, anchor: Path) -> bool:
    deadline = time.time() + READY_TIMEOUT_S
    while time.time() < deadline and child.poll() is None:
        if anchor.is_file() and anchor.stat().st_size > 0:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                return True
            except OSError:
                pass
        time.sleep(0.2)
    return False


def instances(tid: str) -> Tuple[List[dict], str]:
    """本题的实例(主库在前)与业务库名,取自合并后的剧本。"""
    sys.path.insert(0, str(ENGINE))
    from grmp_middleware.grmp_mock.replay.world import load_raw  # noqa: E402  (引擎在镜像里的路径)
    raw = load_raw(SCENES / tid, BASE)
    items = sorted(raw.get("instances") or [], key=lambda i: str(i.get("role", "primary")) != "primary")
    return items, str(raw.get("business_db") or "postgres")


def alias_lines(items: List[dict], db: str) -> List[str]:
    out, n = [], 0
    for it in items:
        if str(it.get("role", "primary")) == "primary":
            note = "主库(默认实例)"
        else:
            n += 1
            note = "备库 %d" % n
        entry = {"name": it["name"], "ip": it["data_ip"], "database": db, "note": note}
        out.append("    - " + json.dumps(entry, ensure_ascii=False))
    return out


def api_line(cfg: dict) -> str:
    n = api_count(WORK / "wl.db")
    if n == 0:
        return "白名单里没有管控 API 条目(未开通:智能体侧按「本环境未开通」处理)"
    extra = " ".join(cfg["api_flags"])
    return "%d 条(接口二按名字调用,结果 type=json)%s" % (n, ";开关 " + extra if extra else "")


def info_block(tid: str, cfg: dict) -> str:
    anchor = json.loads((cfg["share"] / "replay-anchor.json").read_text(encoding="utf-8"))
    items, db = instances(tid)
    base_url = "http://%s:%d%s" % (cfg["host"], cfg["port"], cfg["prefix"])
    token = cfg["token"] if not cfg["token_given"] else "(取自环境变量 GRMP_AUTH_TOKEN,不回显)"
    qc = anchor.get("question_clock") or "-"
    lines = [
        "=" * 78, "GRMP 回放现场已就绪:%s" % tid, "",
        "题面:" + question(tid).replace("\n\n", "\n      "), "",
        "提问时刻 T = %s(东八区;题面钟点 %s,显示偏移 %+d 分钟)" % (
            anchor.get("anchor_local"), qc, int(round(float(anchor.get("display_offset_s") or 0) / 60))),
        "", "接口(均为 POST,与生产 GRMP 相同):",
        "  命令清单  %s/common-operations" % base_url,
        "  执行脚本  %s/common-operations/invoke" % base_url,
        "  认证      请求头 auth: <令牌>(不带 Bearer)",
        "  令牌      %s" % token,
        "  (端口映射不是 8080:%d、或从别的机器连,把地址和端口换成宿主机的)" % cfg["port"],
        "  管控 API  %s" % api_line(cfg), "",
        "智能体侧配置(1.6.1 起同一写法):",
        "  环境变量  GRMP_AUTH_TOKEN=<上面的令牌>  GRMP_PATH_PREFIX=%s" % cfg["prefix"],
        "  $GSDB_HOME/config.yaml:",
        "    connection_mode: api", "    api_connection:",
        "      - host: %s" % cfg["host"], "        port: %d" % cfg["port"], "        token_env: GRMP_AUTH_TOKEN",
        "    instance_aliases:",
    ]
    lines += ["  " + line for line in alias_lines(items, db)]
    lines += ["", "访问日志 %s(Ctrl-C 或 docker stop 结束)" % (cfg["share"] / "grmp-access.jsonl"), "=" * 78]
    return "\n".join(lines)


def start_mock(tid: str, cfg: dict) -> subprocess.Popen:
    share, work = cfg["share"], WORK
    for d in (share, work / "home"):
        d.mkdir(parents=True, exist_ok=True)
    (share / "replay-anchor.json").unlink(missing_ok=True)      # 每次启动都是新的提问时刻
    wl, dropped = prepare_whitelist(work, share)
    if dropped:
        print("白名单删去 %d 条:%s" % (len(dropped), ", ".join(dropped)), flush=True)
    (share / "grmp-access.jsonl").touch()
    child_env = dict(os.environ, GRMP_AUTH_TOKEN=cfg["token"], GRMP_PATH_PREFIX=cfg["prefix"],
                     GSDB_HOME=str(work / "home"))
    return subprocess.Popen(mock_command(tid, cfg, wl), cwd=str(ENGINE), env=child_env)


def cmd_run(tid: str) -> int:
    cfg = run_settings()
    child = start_mock(tid, cfg)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, _frame: child.send_signal(signum))
    if not wait_ready(child, cfg["port"], cfg["share"] / "replay-anchor.json"):
        if child.poll() is None:
            child.terminate()
        print("回放 mock 没能起来(见上面的输出)", file=sys.stderr)
        return child.wait() or 1
    print(info_block(tid, cfg), flush=True)
    rc = child.wait()
    return 0 if rc in (-signal.SIGTERM, -signal.SIGINT) else rc      # docker stop / Ctrl-C 算正常结束


def cmd_health() -> int:
    """容器健康检查:端口通 + 锚点已写。"""
    share = Path(env("GRMP_SHARE_DIR", "/var/lib/grmp-replay"))
    try:
        if (share / "replay-anchor.json").stat().st_size <= 0:
            return 1
        socket.create_connection(("127.0.0.1", int(env("GRMP_PORT", "8080"))), timeout=2).close()
    except (OSError, ValueError):
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("help", "-h", "--help"):
        print(__doc__.strip())
        return 0
    try:
        if args[0] == "list":
            return cmd_list()
        if args[0] == "show" and len(args) == 2:
            return cmd_show(resolve_id(args[1]))
        if args[0] == "selfcheck":
            return cmd_selfcheck([resolve_id(a) for a in args[1:]] or scene_ids())
        if args[0] == "health":
            return cmd_health()
        if len(args) == 1:
            return cmd_run(resolve_id(args[0]))
        raise UsageError("看不懂的参数:%s(help 看用法)" % " ".join(args))
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
