"""env/inspect-run.sh(假 opencode 命令 + 本机假会话接口走一遍发题)与 agents/inspect_opencode.py 的纯函数。
不依赖镜像与 harbor:curl 换成总是健康的桩,opencode 换成按剧本吐事件流的桩,会话接口是 inspect_fake_opencode.Server。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from runpy import run_path

HARBOR = Path(__file__).resolve().parents[1]
agent_mod = run_path(str(HARBOR / "agents" / "inspect_opencode.py"))
_spec = importlib.util.spec_from_file_location("_inspect_fake_opencode", Path(__file__).with_name("inspect_fake_opencode.py"))
fake = sys.modules.get(_spec.name) or importlib.util.module_from_spec(_spec)
if _spec.name not in sys.modules:
    sys.modules[_spec.name] = fake
    _spec.loader.exec_module(fake)

ANCHOR = dt.datetime(2026, 12, 11, 9, 45, 12, tzinfo=dt.timezone(dt.timedelta(hours=8)))
TEMPLATE = '{"instance": "10.0.0.9", "db": "coredb", "alert": {"at": "{{T-10m}}"}, "ref": "DAILY-{{D0}}"}\n'
FOLDER = "2026-12-11/巡检_10.0.0.9_DAILY-20261211_094512_abc123"
FAKE_OPENCODE = r'''#!/usr/bin/env bash
printf '%s\n' "$@" > "$FAKE_DIR/opencode-args.txt"
cat > "$FAKE_DIR/opencode-stdin.txt"
cat "$FAKE_DIR/stream.jsonl"
if [ -n "${FAKE_PUBLISH:-}" ]; then mkdir -p "$INSPECT_NAS/$FAKE_PUBLISH"; fi
exit "${FAKE_RC:-0}"
'''


# 常驻服务的桩:opencode serve / 落盘守护进程记下 PID 后一直跑;健康检查按 PID 文件在不在回答
LONG_LIVED_OPENCODE = r'''#!/usr/bin/env bash
if [ "$1" = serve ]; then echo serve-up; echo $$ > "$FAKE_DIR/serve.pid"; exec sleep 60; fi
''' + FAKE_OPENCODE.split("\n", 1)[1]
LONG_LIVED_PYTHON = r'''#!/usr/bin/env bash
if [ "$1" = /opt/agent/podctl.py ]; then echo $$ > "$FAKE_DIR/archiver.pid"; exec sleep 60; fi
exec "%s" "$@"
'''
HEALTH_BY_PIDFILE = r'''#!/usr/bin/env bash
for url in "$@"; do :; done
case "$url" in
  */global/health) [ -f "$FAKE_DIR/serve.pid" ] ;;
  */health) [ -f "$FAKE_DIR/archiver.pid" ] ;;
  *) exit 0 ;;
esac
'''


def _kill_pidfiles(tmp: Path) -> None:
    for name in ("serve", "archiver"):
        try:
            os.kill(int((tmp / ("%s.pid" % name)).read_text().strip()), 9)
        except (OSError, ValueError):
            pass


@unittest.skipUnless(shutil.which("bash"), "需要 bash")
class InspectRunScriptTest(unittest.TestCase):
    """渲染 → (服务已健康,不起)→ 发题参数 → 等收尾(补打重写那一轮)→ 等落盘 → 记录。"""

    def run_script(self, template: str, messages: list, stream: list, **env) -> tuple[subprocess.CompletedProcess, Path]:
        tmp, full_env = self.prepare(messages, stream, {}, **env)
        proc = subprocess.run(["bash", str(tmp / "inspect-run.sh"), template], env=full_env, capture_output=True,
                              text=True, timeout=90)
        return proc, tmp

    def prepare(self, messages: list, stream: list, stubs: dict, **env) -> tuple[Path, dict]:
        """临时目录里放好 inspect-run.sh、它用的 lib、桩命令(stubs 覆盖默认的)与环境。"""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        srv = self.enterContext(fake.Server(messages))
        shutil.copy(HARBOR / "env" / "inspect-run.sh", tmp / "inspect-run.sh")
        for name in ("gsdb_inspect_trigger.py", "gsdb_inspect_session.py", "gsdb_scene_time.py"):
            shutil.copy(HARBOR / "lib" / name, tmp / name)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        scripts = {"opencode": FAKE_OPENCODE, "curl": "#!/usr/bin/env bash\nexit 0\n",
                   "python3": '#!/usr/bin/env bash\nexec "%s" "$@"\n' % sys.executable, **stubs}
        for name, text in scripts.items():
            (bin_dir / name).write_text(text, encoding="utf-8")
            (bin_dir / name).chmod(0o755)
        (tmp / "stream.jsonl").write_text("".join(line + "\n" for line in stream), encoding="utf-8")
        (tmp / "anchor.json").write_text(json.dumps({"anchor_epoch": ANCHOR.timestamp(), "tz": "Asia/Shanghai"}))
        full_env = dict(os.environ, PATH="%s:%s" % (bin_dir, os.environ.get("PATH", "")), FAKE_DIR=str(tmp),
                        EVAL_AGENT_LOGS=str(tmp / "logs"), EVAL_REPLAY_ANCHOR=str(tmp / "anchor.json"),
                        INSPECT_NAS=str(tmp / "nas"), INSPECT_HOME=str(tmp / "home"), WORKSPACE=str(tmp),
                        OPENCODE_PORT=str(srv.port), INSPECT_ARCHIVE_WAIT_S="2", INSPECT_SETTLE_S="0.2",
                        INSPECT_FOLLOW_S="20", **env)
        full_env.pop("OPENCODE_SERVER_PASSWORD", None)
        full_env.pop("INSPECT_WORK", None)
        return tmp, full_env

    def test_pipe_closes_while_services_keep_running(self):
        """服务要现起(opencode serve 与落盘守护进程常驻)时,脚本一退出,外层管道就收到 EOF —— 照 run_command 的写法
        `inspect-run.sh … 2>&1 </dev/null | tee` 跑,docker exec 不会挂住(rc2 真模型试跑:常驻服务的父 shell 握着管道)。"""
        first = fake.first_round()
        stubs = {"opencode": LONG_LIVED_OPENCODE, "python3": LONG_LIVED_PYTHON % sys.executable, "curl": HEALTH_BY_PIDFILE,
                 "setsid": '#!/usr/bin/env bash\nexec "$@"\n'}
        tmp, env = self.prepare(first + fake.rewrite_round(), fake.stream_lines(first), stubs, FAKE_PUBLISH=FOLDER)
        self.addCleanup(_kill_pidfiles, tmp)
        try:
            proc = subprocess.run(["bash", "-c", 'bash "$0" "$1" 2>&1 </dev/null | cat', str(tmp / "inspect-run.sh"),
                                   TEMPLATE], env=env, capture_output=True, text=True, timeout=45)
        except subprocess.TimeoutExpired:
            self.fail("inspect-run.sh 跑完后外层管道 45 秒没收到 EOF:有后台进程握着管道(看 start_bg)")
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:])
        self.assertIn('"settle": "done"', (tmp / "logs" / "inspect-run.json").read_text(encoding="utf-8"))
        for name in ("serve", "archiver"):          # 服务确实还在跑(脱离了脚本,不是被等到结束的)
            pid = int((tmp / ("%s.pid" % name)).read_text().strip())
            os.kill(pid, 0)
        self.assertIn("serve-up", (tmp / "logs" / "inspect-serve.log").read_text(encoding="utf-8"))

    def test_sends_trigger_follows_rewrite_and_records(self):
        first = fake.first_round()
        proc, tmp = self.run_script(TEMPLATE, first + fake.rewrite_round(), fake.stream_lines(first),
                                    FAKE_PUBLISH=FOLDER, INSPECT_RUN_MODEL="deepseek/deepseek-chat")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        events = [json.loads(x) for x in proc.stdout.splitlines() if x.startswith("{")]
        self.assertEqual(len(events), len(fake.stream_lines(first)) + 3)          # 重写那一轮补在后面
        self.assertEqual(events[-2]["part"]["text"], fake.FINAL)
        self.assertEqual(sum(e["type"] == "step_finish" for e in events), 3)
        sent = (tmp / "logs" / "inspect-trigger.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(sent)["ref"], "DAILY-20261211")
        args = (tmp / "opencode-args.txt").read_text(encoding="utf-8").split("\n")
        self.assertEqual(args[:7], ["run", "--attach", "http://127.0.0.1:%d" % self.port_of(args), "--agent", "inspector",
                                    "--format", "json"])
        for flag, value in (("--title", "DAILY-20261211"), ("--model", "deepseek/deepseek-chat")):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.assertNotIn("--dangerously-skip-permissions", args)                 # 与生产调度一致
        # 报文从标准输入给:opencode run 会把带空格的消息参数整个加上引号再发(实测 rc3:会话里存成 JSON 字符串),
        # 标准输入原样发;命令行上没有消息参数,也不带 --
        self.assertNotIn("--", args)
        self.assertNotIn(sent.strip(), args)
        self.assertEqual((tmp / "opencode-stdin.txt").read_text(encoding="utf-8"), sent.strip())   # 去掉了结尾换行
        record = json.loads((tmp / "logs" / "inspect-run.json").read_text(encoding="utf-8"))
        self.assertEqual(record, {"session_id": fake.SID, "opencode_rc": 0, "folder": FOLDER,
                                  "work": str(tmp / "home" / "inspect"), "settle": "done", "appended": 3})

    @staticmethod
    def port_of(args: list[str]) -> int:
        return int(args[2].rsplit(":", 1)[1])

    def test_aborted_session_not_waited(self):
        first = fake.first_round()
        aborted = first + [fake.assistant("msg_a3", fake.step("msg_a3", 3, text="半截")[:2],
                                          error={"name": "MessageAbortedError"})]
        proc, tmp = self.run_script('{"instance": "10.0.0.9"}', aborted, fake.stream_lines(first), FAKE_RC="3")
        self.assertEqual(proc.returncode, 3)
        self.assertNotIn("--title", (tmp / "opencode-args.txt").read_text(encoding="utf-8").split("\n"))
        record = json.loads((tmp / "logs" / "inspect-run.json").read_text(encoding="utf-8"))
        self.assertEqual((record["folder"], record["opencode_rc"], record["settle"], record["appended"]),
                         ("", 3, "error", 0))
        self.assertIn("还没有会话", proc.stderr)

    def test_bad_template_not_sent(self):
        proc, tmp = self.run_script('{"instance": "x", "a": "{{T-1.5h}}"}', [], [])
        self.assertEqual(proc.returncode, 1)
        self.assertFalse((tmp / "opencode-args.txt").exists())
        self.assertIn("渲染失败", proc.stderr)


class AgentCommandTest(unittest.TestCase):
    def test_run_command_quotes_instruction(self):
        cmd = agent_mod["run_command"]("{\"instance\": \"it's\"}", "/logs/agent/opencode.txt")
        self.assertIn("/opt/eval/inspect-run.sh '{\"instance\": \"it'\"'\"'s\"}' 2>&1 </dev/null", cmd)
        self.assertTrue(cmd.endswith("| stdbuf -oL tee /logs/agent/opencode.txt"))

    def test_sent_instruction(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(agent_mod["sent_instruction"](Path(td), "原题面"), "原题面")
            (Path(td) / "inspect-trigger.json").write_text('{"instance": "x"}\n', encoding="utf-8")
            self.assertEqual(agent_mod["sent_instruction"](Path(td), "原题面"), '{"instance": "x"}')

    def test_readback_from_container(self):
        cmd = agent_mod["readback_command"](Path("/logs/agent"))
        self.assertIn("cat /logs/agent/inspect-trigger.json", cmd)
        self.assertIn("/logs/agent/opencode.txt", cmd)
        self.assertTrue(cmd.rstrip().endswith("true"))                          # 读不到也不让 exec 失败
        out = ('{"instance": "x", "ref": "R1"}\n' + agent_mod["READBACK_SEP"] + "\n"
               '{"type":"error","error":{"name":"APIError","data":{"message":"rate limited"}}}\n'
               '{"type":"error","error":{"name":"MessageAbortedError"}}\n不是 JSON\n')
        sent, events = agent_mod["parse_readback"](out)
        self.assertEqual(sent, '{"instance": "x", "ref": "R1"}')
        self.assertEqual(agent_mod["fatal_errors"](events), ["rate limited"])
        self.assertEqual(agent_mod["parse_readback"](""), ("", []))
        self.assertEqual(agent_mod["parse_readback"](None), ("", []))

    def test_capture_work_dir(self):
        with tempfile.TemporaryDirectory() as td:
            logs, work = Path(td) / "logs", Path(td) / "work"
            sid = "ses_abc123"
            (work / sid / "ledger").mkdir(parents=True)
            (work / sid / "status.json").write_text("{}", encoding="utf-8")
            (work / sid / "ledger" / "L.json").write_text('{"items": []}', encoding="utf-8")
            logs.mkdir()
            cmd = agent_mod["capture_command"](logs)
            self.assertEqual(subprocess.run(["bash", "-c", cmd]).returncode, 0)            # 还没有 inspect-run.json:不报错
            self.assertFalse((logs / "inspect-work").exists())
            (logs / "inspect-run.json").write_text(json.dumps({"session_id": sid, "work": str(work)}), encoding="utf-8")
            self.assertEqual(subprocess.run(["bash", "-c", cmd]).returncode, 0)
            self.assertTrue((logs / "inspect-work" / sid / "ledger" / "L.json").is_file())
            self.assertTrue((logs / "inspect-work" / sid / "status.json").is_file())
            (logs / "inspect-run.json").write_text(json.dumps({"session_id": "../../etc", "work": str(work)}), encoding="utf-8")
            self.assertEqual(subprocess.run(["bash", "-c", cmd]).returncode, 0)            # 会话号不合规:不拷
            self.assertEqual(sorted(p.name for p in (logs / "inspect-work").iterdir()), [sid])
            # 超过上限:只拷台账与 review / status / state,留一句说明
            (work / sid / "big.bin").write_bytes(b"x" * 4096)
            (logs / "inspect-run.json").write_text(json.dumps({"session_id": sid, "work": str(work)}), encoding="utf-8")
            shutil.rmtree(logs / "inspect-work")
            small = dict(os.environ, EVAL_INSPECT_CAPTURE_MAX_BYTES="1024")
            self.assertEqual(subprocess.run(["bash", "-c", cmd], env=small).returncode, 0)
            got = sorted(str(p.relative_to(logs / "inspect-work" / sid)) for p in (logs / "inspect-work" / sid).rglob("*") if p.is_file())
            self.assertEqual(got, ["_capture_note.txt", "ledger/L.json", "status.json"])

    def test_aborted_is_not_fatal(self):
        events = [{"type": "text"},
                  {"type": "error", "error": {"name": "MessageAbortedError", "data": {"message": "已中止"}}},
                  {"type": "error", "error": {"name": "APIError", "data": {"message": "rate limited"}}},
                  {"type": "error", "error": "boom"}]
        self.assertEqual(agent_mod["fatal_errors"](events), ["rate limited", "boom"])


if __name__ == "__main__":
    unittest.main()
