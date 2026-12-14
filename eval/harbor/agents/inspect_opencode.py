"""Harbor 的巡检智能体(巡检题 H-INS-*,v1.7.0):bin/run.sh 在 KIND=inspect 时用 `-a inspect_opencode:InspectOpenCode`
(PYTHONPATH 加 eval/harbor/agents)。

与内置 `-a opencode` 只差一处:不在容器里直接 `opencode run`,改执行 /opt/eval/inspect-run.sh(env/inspect-run.sh):
渲染触发报文 → 起 opencode serve 与落盘守护进程 → `opencode run --attach … --agent inspector --format json` → 等收尾
(收尾那一轮补进事件流)→ 等落盘。超时被巡检看门狗中止(MessageAbortedError)不当智能体出错:兜底结论在 NAS 上,照常判分。
配置下发(--ak opencode_config,写进 ~/.config/opencode/opencode.json)、事件流 tee 成 opencode.txt、转 ATIF 轨迹都沿用内置
智能体;轨迹里的用户一轮换成实际发出的报文(inspect-run.sh 写的 inspect-trigger.json),不是带占位符的题面。

按 harbor 0.27.0 的 OpenCode.run 写(README「已知坑」记着):升级 Harbor 后对照一遍它的 run()。
本机没有 harbor 时(单测)只加载下面的纯函数,不定义智能体类。
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path

RUN_SCRIPT = "/opt/eval/inspect-run.sh"
SENT_TRIGGER = "inspect-trigger.json"
NVM = "[ -f ~/.nvm/nvm.sh ] && . ~/.nvm/nvm.sh; "
# 超时被巡检看门狗中止(落盘守护进程 abort)是巡检的正常结局之一:兜底结论在 NAS 上,照常判分,不当智能体出错
ABORTED = frozenset({"MessageAbortedError"})


def run_command(instruction: str, output_path: str) -> str:
    """容器里执行的命令:题面作为唯一参数交给 inspect-run.sh,stdout(opencode 的 JSON 事件流)tee 成 opencode.txt。"""
    return "%s%s %s 2>&1 </dev/null | stdbuf -oL tee %s" % (
        NVM, RUN_SCRIPT, shlex.quote(instruction), shlex.quote(output_path))


def fatal_errors(events: list) -> list[str]:
    """事件流里的 error 事件 → 说明;已中止(ABORTED)不算。与内置 OpenCode._error_messages 同一取法。"""
    out = []
    for event in events:
        error = event.get("error") if isinstance(event, dict) and event.get("type") == "error" else None
        if error is None or (isinstance(error, dict) and error.get("name") in ABORTED):
            continue
        data = error.get("data") if isinstance(error, dict) else None
        message = data.get("message") if isinstance(data, dict) else None
        out.append(str(message or (error.get("name") if isinstance(error, dict) else "") or error))
    return out


READBACK_SEP = "----8<---- inspect-run events ----8<----"


def readback_command(logs_dir: Path) -> str:
    """发题后在容器里读回:实际发出的报文、事件流里的 error 事件。Harbor 要等 run() 返回后才把日志目录拷回宿主机
    (没挂载时),run() 里读宿主机那份读不到(rc2 / rc3 试跑轨迹的用户一轮都还是带占位符的题面)。读不到也不让 exec 失败。"""
    logs = Path(logs_dir).as_posix()
    return "cat %s/%s 2>/dev/null; printf '\\n%%s\\n' %s; grep -F '\"type\":\"error\"' %s/opencode.txt 2>/dev/null; true" % (
        shlex.quote(logs), SENT_TRIGGER, shlex.quote(READBACK_SEP), shlex.quote(logs))


WORK_COPY = "inspect-work"
CAPTURE_MAX_BYTES = 32 * 1024 * 1024     # 实测工作目录 150~250 KB;超过这个数只拷台账、review.json、status.json、state.json
_CAPTURE = """import json, os, pathlib, re, shutil, sys
logs = pathlib.Path(sys.argv[1])
limit = int(os.environ.get("EVAL_INSPECT_CAPTURE_MAX_BYTES") or %d)
rec = json.loads((logs / "inspect-run.json").read_text(encoding="utf-8"))
sid = str(rec.get("session_id") or "")
src = pathlib.Path(str(rec.get("work") or "")) / sid
if re.fullmatch(r"ses[A-Za-z0-9_-]{1,80}", sid) and src.is_dir():
    dest = logs / "%s" / sid
    files = [p for p in src.rglob("*") if p.is_file() and not p.is_symlink()]
    total = sum(p.stat().st_size for p in files)
    keep = files if total <= limit else [p for p in files if p.name in ("review.json", "status.json", "state.json")
                                         or (p.parent.name == "ledger" and p.suffix == ".json" and p.stat().st_size <= limit)]
    for p in keep:
        target = dest / p.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, target)
    if len(keep) < len(files):
        (dest / "_capture_note.txt").write_text("工作目录共 %%d 字节,超过 %%d,只拷了台账与 review/status/state" %% (total, limit))
""" % (CAPTURE_MAX_BYTES, WORK_COPY)


def capture_command(logs_dir: Path) -> str:
    """发题后把这次巡检的工作目录(status.json、state.json、trigger.json、ledger/ 台账副本,rc15 起还有 review.json)拷进日志目录
    的 inspect-work/<会话>/:trial 目录里就留着真实台账,离线复盘(answer_review 影子统计等)不用重放。读不到也不让 exec 失败。"""
    return "python3 -I -c %s %s 2>/dev/null; true" % (shlex.quote(_CAPTURE), shlex.quote(Path(logs_dir).as_posix()))


def parse_readback(stdout) -> tuple[str, list]:
    """readback_command 的输出 → (发出的报文, error 事件)。"""
    sent, _sep, rest = str(stdout or "").partition(READBACK_SEP)
    events = []
    for line in rest.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return sent.strip(), events


def sent_instruction(logs_dir: Path, fallback: str) -> str:
    """实际发出的报文(宿主机这边的 logs 目录里);读不到就用题面原文。"""
    try:
        text = (Path(logs_dir) / SENT_TRIGGER).read_text(encoding="utf-8").strip()
    except OSError:
        return fallback
    return text or fallback


try:
    from harbor.agents.installed.base import NonZeroAgentExitCodeError, with_prompt_template
    from harbor.agents.installed.opencode import OpenCode
except ImportError:          # 本机单测:没有 harbor
    OpenCode = None

if OpenCode is not None:
    class InspectOpenCode(OpenCode):
        """内置 OpenCode,执行命令换成 inspect-run.sh。"""

        def _agent_env(self) -> dict:
            env = dict(self.model_connection.env)
            env["OPENCODE_FAKE_VCS"] = "git"
            env["XDG_DATA_HOME"] = (self.environment_logs_dir / "opencode" / "xdg-data").as_posix()
            env["XDG_STATE_HOME"] = (self.environment_logs_dir / "opencode" / "xdg-state").as_posix()
            env["INSPECT_RUN_MODEL"] = self._execution_model_name()
            return env

        @with_prompt_template
        async def run(self, instruction, environment, context) -> None:
            self._instruction = instruction
            if not self.model_name:
                raise ValueError("Model name must be in the format provider/model_name")
            env = self._agent_env()
            for command in (self._build_register_skills_command(), self._build_register_config_command()):
                if command:
                    await self.exec_as_agent(environment, command=command, env=env)
            output = (self.environment_logs_dir / self._OUTPUT_FILENAME).as_posix()
            await self.exec_as_agent(environment, command=run_command(instruction, output), env=env)
            sent, events = await self._read_back(environment, env)
            await self._capture_work(environment, env)
            self._instruction = sent or sent_instruction(self.logs_dir, instruction)
            if messages := fatal_errors(events or self._parse_stdout()):
                raise NonZeroAgentExitCodeError("OpenCode emitted error event(s): " + "; ".join(messages[:3]))

        async def _capture_work(self, environment, env: dict) -> None:
            """巡检工作目录拷进日志目录(capture_command);失败只记一句,不影响本次试跑。"""
            try:
                await self.exec_as_agent(environment, command=capture_command(self.environment_logs_dir), env=env)
            except Exception as exc:          # noqa: BLE001
                self.logger.warning("拷巡检工作目录失败:%s", exc)

        async def _read_back(self, environment, env: dict) -> tuple[str, list]:
            """容器里读回发出的报文与 error 事件;读不成返回空,调用方退回读宿主机那份。"""
            try:
                result = await self.exec_as_agent(environment, command=readback_command(self.environment_logs_dir), env=env)
            except Exception as exc:          # noqa: BLE001  读回只是补轨迹的用户一轮,失败不影响本次试跑
                self.logger.warning("读回发出的报文失败:%s", exc)
                return "", []
            return parse_readback(getattr(result, "stdout", ""))
