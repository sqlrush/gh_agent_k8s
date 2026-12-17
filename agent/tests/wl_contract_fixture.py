"""L1 协议契约测试(test_wl_contract_*.py)共用:起协议 mock 子进程(随机端口,结束按 PID 停),用 gaussdb-whitelist 的命令行取数。

mock 用回放后端(不连库):统一环境 scenarios/_base 叠一份测试自己写的小世界(备库冲突分项等),额外条目组取
scenarios/_base/whitelist/(site_samples、tripwires、adhoc_pack),基础白名单按登记目录生成(与 grmp_register 同一套)。
协议、信封、分页、参数校验、文本替换、访问日志都是 mock 原样的;数据由回放按世界算出,与题目环境同一套。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

AGENT = pathlib.Path(__file__).resolve().parents[1]
REPO = AGENT.parent
SCENARIOS = REPO / "eval" / "harbor" / "scenarios"
BASE = SCENARIOS / "_base"
GROUPS = BASE / "whitelist"
SCRIPT = AGENT / "skills" / "gaussdb-whitelist" / "scripts" / "whitelist.py"
TOKEN = "0123456789abcdef0123456789abcdef"
PRIMARY, STANDBY1, STANDBY2 = "10.0.0.9", "10.0.0.10", "10.0.0.11"

if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

from common.grmp import paths as grmp_paths  # noqa: E402

WORLD = """question_clock: "15:30:00"
standby_conflicts:
  - {instance: db-standby2, db: coredb, snapshot: 412, lock: 3}
roles:
  - {name: rpt_user, connlimit: 50}
"""

_BASE_DB: Dict[str, pathlib.Path] = {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def base_db(cache_dir: pathlib.Path) -> pathlib.Path:
    """按登记目录生成的基础白名单库(一个测试进程生成一次,各 mock 拷一份用)。"""
    if "db" not in _BASE_DB:
        db = cache_dir / "base-wl.db"
        res = subprocess.run([sys.executable, "-m", "grmp_middleware.grmp_register", "--registry", "scripts/registry",
                              "--db", str(db)], cwd=str(AGENT), capture_output=True, text=True, timeout=300)
        if res.returncode != 0:
            raise RuntimeError("登记基础白名单失败:%s" % (res.stderr[-2000:] or res.stdout[-2000:]))
        _BASE_DB["db"] = db
    return _BASE_DB["db"]


def wait_port(port: int, proc: subprocess.Popen, err_file: pathlib.Path, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("mock 启动失败:%s" % err_file.read_text(encoding="utf-8", errors="replace")[-3000:])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("mock 端口 %d 没起来" % port)


def make_session(home: pathlib.Path, port: int, data_ip: str, route_db: str = "coredb") -> str:
    """登录后的会话句柄。route_db:登录时核实过切库的业务库(空 = 没核实,业务库条目按 postgres 执行)。"""
    code = ("import sys; sys.path.insert(0, %r)\n"
            "from common import session\nfrom common.config import Connection\n"
            "print(session.save(Connection(name='wl', type='gaussdb', host='127.0.0.1', port=%d, database='coredb', "
            "user='u', driver='grmp', data_ip=%r, route_db=%r)))" % (str(AGENT), port, data_ip, route_db))
    env = {**os.environ, "GSDB_HOME": str(home)}
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


class ContractMock:
    """一个 mock 进程 + 一个会话目录。flags:追加给 mock 的开关;groups:引入的额外条目组。"""

    def __init__(self, root: pathlib.Path, cache: pathlib.Path, groups: Sequence[str] = ("site_samples", "tripwires"),
                 flags: Sequence[str] = (), world: str = WORLD, data_ip: str = PRIMARY):
        self.root, self.cache = root, cache
        self.groups, self.flags, self.world_text, self.data_ip = tuple(groups), tuple(flags), world, data_ip
        self.home, self.reports = root / "home", root / "reports"
        self.store, self.log, self.world = root / "wl.db", root / "access.jsonl", root / "world"
        self.err_file = root / "mock.err"
        self.port = free_port()
        self.proc: Optional[subprocess.Popen] = None
        self.handles: Dict[str, str] = {}

    def start(self) -> "ContractMock":
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copy(base_db(self.cache), self.store)
        self.world.mkdir(parents=True, exist_ok=True)
        (self.world / "world.yaml").write_text(self.world_text, encoding="utf-8")
        argv = [sys.executable, "-m", "grmp_middleware.grmp_mock", "--backend", "replay", "--world", str(self.world),
                "--world-base", str(BASE), "--no-latency", "--anchor-file", str(self.root / "anchor.json"),
                "--port", str(self.port), "--db", str(self.store), "--access-log", str(self.log), "--bank-like",
                "--extra-dir", str(GROUPS)]
        argv += ["--extra-groups", ",".join(self.groups)] if self.groups else []
        env = {**os.environ, "GRMP_AUTH_TOKEN": TOKEN, grmp_paths.PREFIX_ENV: grmp_paths.EXAMPLE_PREFIX}
        # stderr 写文件而不是管道:调用多了管道写满会把 mock 卡住
        with self.err_file.open("wb") as err:
            self.proc = subprocess.Popen(argv + list(self.flags), env=env, stdout=subprocess.DEVNULL,
                                         stderr=err, cwd=str(AGENT))
        wait_port(self.port, self.proc, self.err_file)
        self.home.mkdir(parents=True, exist_ok=True)
        return self

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, 15)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.kill(self.proc.pid, 9)
                self.proc.wait(timeout=10)

    def __enter__(self) -> "ContractMock":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def handle(self, data_ip: Optional[str] = None, route_db: str = "coredb") -> str:
        key = "%s/%s" % (data_ip or self.data_ip, route_db)
        if key not in self.handles:
            self.handles[key] = make_session(self.home, self.port, data_ip or self.data_ip, route_db)
        return self.handles[key]

    def env(self, **extra: str) -> Dict[str, str]:
        base = {k: v for k, v in os.environ.items() if not k.startswith("GSDB_WL_")}
        return {**base, "GSDB_HOME": str(self.home), "GRMP_AUTH_TOKEN": TOKEN, "GSDB_REPORTS_DIR": str(self.reports),
                grmp_paths.PREFIX_ENV: grmp_paths.EXAMPLE_PREFIX, "GSDB_WL_USER_ID": "999999999",
                "GSDB_WL_BUDGET": "99,99,99", **extra}             # 预算单独测(C-15),其余用例不受次数影响

    def wl(self, *args: str, data_ip: Optional[str] = None, stdin: Optional[str] = None, session: bool = True,
           route_db: str = "coredb", **env: str) -> Tuple[int, Any, str, str]:
        argv = [sys.executable, str(SCRIPT)] + list(args) + ["--format", "json"]
        if session:
            argv += ["--session", self.handle(data_ip, route_db)]
        res = subprocess.run(argv, input=stdin, capture_output=True, text=True, env=self.env(**env), timeout=120)
        try:
            data = json.loads(res.stdout) if res.stdout.strip() else None
        except ValueError:
            data = None
        return res.returncode, data, res.stdout, res.stderr

    def calls(self) -> List[Dict[str, Any]]:
        if not self.log.exists():
            return []
        rows = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]
        return [r for r in rows if r.get("op") == "invoke"]

    def stderr_text(self) -> str:
        """mock 的 stderr(写在 mock.err 里)。"""
        return self.err_file.read_text(encoding="utf-8", errors="replace") if self.err_file.exists() else ""

    def reset_budget(self) -> None:
        folder = self.home / "wl-budget"
        for p in folder.glob("*.json") if folder.is_dir() else []:
            p.unlink()
