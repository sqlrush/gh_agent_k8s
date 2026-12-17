"""标准解运行器(在被测容器里,以 agent 身份执行;bin/oracle_check.sh 拷进去调用)。

    python3 -I oracle_run.py <solve.sh> <answer.md> <instruction.md> <轨迹输出路径>

solve.sh 一行一条命令(# 开头与空行跳过),就是「标准解」里智能体该执行的那几条技能命令。命令里的 {session}
会换成前面 login.py 输出的会话句柄。每条命令的输出(标准输出 + 标准错误,与 opencode 的 bash 工具一样)
连同 answer.md(标准回答)拼成一份 ATIF 轨迹,形状与 Harbor 从 opencode 事件流转出来的一致,验证器照常能读。
answer.md 里的 {{re:正则}} 换成「在全部命令输出里第一次匹配到的第 1 组」——每次 trial 都不同的会话号、
unique_sql_id 这类值从脚本输出里现取(取不到就留空并报一句)。
回放题(H-*)的 answer.md 还可以写时刻占位符 {{T-40m}},按回放 mock 写在共享卷的锚点渲染成模型看到的钟点
(渲染函数在 tests/gsdb_scene_time.py,oracle_check.sh 把 tests/ 拷到本文件旁边)。
回放题的命令里的 $(date -d '-15 min' '+格式') 也按显示钟点展开(mock 把库的钟点对齐到题面钟点,与容器时钟差
锚点里的 display_offset_s;交给容器的 date 会差出这段偏移)。没有锚点文件(非回放题)时照旧交给 bash。

巡检题(H-INS-*)加第 5 个参数 --inspect(bin/oracle_check.sh 按 task.toml 的 kind = "inspect" 传):题面是触发报文模板,
按锚点渲染成发出的报文(写 inspect-trigger.json,轨迹的用户一轮也换成它),合成一个 opencode 会话,照插件注入会话环境
(INSPECT_SESSION_ID 等)跑标准解 —— start / check / record / render 与真实会话一样写工作目录的 status.json;收尾用被测镜像
里的落盘守护进程把标准回答落到 /nas/inspect,写 inspect-run.json(mode=oracle)。细节见 lib/gsdb_inspect_oracle.py。
巡检回执(start 的输出)没有「会话句柄：」行,{session} 取回执里的 --session(只认带「## 巡检首诊回执」的输出)。
{eid:键} / {eid:键@槽}:展开这条命令时读 {ledger} 指向的证据台账 JSON(前面的技能刚写的,同一容器 / 同一台机器),
取 items 里第一条「source 等于键,或摘要里有『发现 键』」的证据编号;写了 @后缀 再要求 metric(巡检事实的槽名存在这里)
或 category(如 WDR 各维度的「Database Stat」)等于它。取不到就报错,不留空、不猜(start 首诊记几条每次不一样,写死的 E 号会整体错位)。replay_smoke 用同一份 expand_eids。
只用标准库。
"""
from __future__ import annotations

import concurrent.futures
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from runpy import run_path

HANDLE = re.compile(r"会话句柄：`([a-z0-9]{8,16})`")
SNAPSHOT_WINDOW = re.compile(r"建议窗口：`--begin ([0-9]+) --end ([0-9]+)`")
ROOT_SESSION = re.compile(r"\[(E\d+)\] 阻塞根会话 ([0-9]+)\(")
# 巡检首诊回执(common/inspect/receipt.py 的 TITLE):没有「会话句柄：」行,句柄在「下一步」等处的 --session 里
# (句柄是 4~16 位小写字母或数字,common/session.py)。只在带这个标题的输出里认,诊断题的输出不受影响
RECEIPT_TITLE = "## 巡检首诊回执"
RECEIPT_SESSION = re.compile(r"--session ([a-z0-9]{4,16})(?![A-Za-z0-9_])")
# 证据编号占位符 {eid:键} / {eid:键@槽}:键是发现代码(如 XACT_IDLE)或来源(如 api:api.tpops.alarm.records、sql:health.conn_states、
# triage.lock_chain、record:gaussdb-lockwait),@ 后缀比条目的 metric 或 category:巡检信息槽(phenomenon / time / object …)、
# 诊断记录的指标名(概况、临时文件溢出 …)或维度(Database Stat、Load Profile …)
EID = re.compile(r"\{eid:([^{}@\n]+?)(?:@([^{}@\n]+?))?\}")
# 白名单条目编号占位符 {wl:名字}(v1.7.1):编号是白名单库装载时分配的(宽口径、按申请导入的条目每个环境都可能不同),
# 取前面 whitelist.py search 输出里候选标题「#### #<编号> <名字>(…」的编号
WL_CANDIDATE = re.compile(r"(?m)^#### #(\d+) (\S+?)(?=（|\()")
WL_ID = re.compile(r"\{wl:([^{}\s]+)\}")


def commands(path: Path) -> list[str]:
    out = []
    lines = iter(path.read_text(encoding="utf-8").splitlines())
    for line in lines:
        line = line.strip()
        if line.startswith("# FANOUT:"):
            out.append(line[2:].strip())
        elif line.startswith("# EXPECT_EXIT "):
            out.append(line[2:])
        elif line and not line.startswith("#"):
            marker = re.search(r"<<'([A-Z_]+)'$", line)
            if marker:
                block = []
                for body in lines:
                    block.append(body)
                    if body == marker.group(1):
                        break
                else:
                    raise ValueError("标准解的输入缺少结束标记")
                line = "\n".join([line, *block])
            out.append(line)
    return out


def run(cmd: str, env: dict | None = None) -> tuple[int, str]:
    try:
        res = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=900, env=env)
    except subprocess.TimeoutExpired:
        return 124, "标准解命令超时"
    return res.returncode, (res.stdout or "") + (res.stderr or "")


def bindings(output):
    # 只允许从本次成功工具输出取值，并限制可插入命令的字符。
    patterns = {
        "session": HANDLE,
        "ledger": r"台账文件：(/[-./0-9a-zA-Z_]+\.json)",
        "lock_eid": r"\[(E\d+)\] 阻塞根会话",
        "share_eid": r"\[(E\d+)\] 同次会话采样",
        "plan_eid": r"本次计划证据：\[(E\d+)\]",
    }
    found = {}
    for key, pattern in patterns.items():
        match = re.search(pattern, output)
        if match:
            found[key] = match[1]
    receipt = RECEIPT_SESSION.search(output) if "session" not in found and RECEIPT_TITLE in output else None
    if receipt:
        found["session"] = receipt[1]
    root = ROOT_SESSION.search(output)
    if root:
        found["lock_eid"], found["root_session"] = root.groups()
    window = SNAPSHOT_WINDOW.search(output)
    if window:
        found["begin_snap"], found["end_snap"] = window.groups()
    for m in WL_CANDIDATE.finditer(output):
        found.setdefault("wl:" + m.group(2), m.group(1))
    return found


def expand_wl_ids(cmd: str, values: dict) -> str:
    """{wl:名字} 换成前面检索输出里这条候选的编号;取不到抛 ValueError(不留空、不猜)。"""
    def one(m: re.Match) -> str:
        key = "wl:" + m.group(1)
        if key not in values:
            raise ValueError("前面的白名单检索输出里没有候选 %s" % m.group(1))
        return values[key]
    return WL_ID.sub(one, cmd)


def _ledger_items(values: dict) -> tuple[str, list]:
    """{ledger} 指向的台账 → (文件名, items);没给台账、读不了、形状不对都抛 ValueError。"""
    path = values.get("ledger")
    if not path:
        raise ValueError("前面的命令没给出台账文件(ledger),{eid:…} 取不到证据编号")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("读不了台账 %s:%s" % (path, exc)) from None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("台账 %s 里没有 items 列表" % path)
    return Path(path).name, items


def eid_of(items: list, key: str, slot: str = "") -> str:
    """台账 items 里第一条匹配的证据编号:source 等于键,或摘要里有「发现 键」;给了 @后缀(slot)再要求条目的
    metric、category(或将来的 slot 字段)之一等于它。"""
    found = re.compile(r"发现 %s(?![A-Za-z0-9_])" % re.escape(key))
    for item in items:
        if not isinstance(item, dict) or not re.fullmatch(r"E\d+", str(item.get("id") or "")):
            continue
        if slot and slot not in (item.get("metric"), item.get("category"), item.get("slot")):
            continue
        if item.get("source") == key or found.search(str(item.get("summary") or "")):
            return str(item["id"])
    return ""


def expand_eids(cmd: str, values: dict) -> str:
    """命令里的 {eid:键} / {eid:键@槽} 换成台账里的证据编号;取不到抛 ValueError(说清哪个键、哪份台账、有几条)。"""
    if not EID.search(cmd):
        return cmd
    name, items = _ledger_items(values)

    def one(m: re.Match) -> str:
        key, slot = m.group(1).strip(), (m.group(2) or "").strip()
        eid = eid_of(items, key, slot)
        if not eid:
            raise ValueError("台账 %s(%d 条)里没有%s「%s」的证据%s" % (
                name, len(items), "发现代码" if re.fullmatch(r"[A-Z][A-Z0-9_]+", key) else "来源",
                key, "(@%s:metric / category 都对不上)" % slot if slot else ""))
        return eid

    return EID.sub(one, cmd)


def run_commands(solve: Path, steps: list[dict], env: dict | None = None) -> list[str]:
    """逐条跑标准解,工具调用记进 steps;env:巡检题注入了会话环境的环境(None = 继承本进程)。"""
    values = {}
    errors = []
    expected = 0
    for i, cmd in enumerate(commands(solve), 1):
        if cmd.startswith("EXPECT_EXIT "):
            expected = int(cmd.split()[1])
            continue
        missing_args = set(re.findall(r"\{(session|ledger|lock_eid|root_session|share_eid|plan_eid|begin_snap|end_snap)\}", cmd)) - values.keys()
        if missing_args:
            errors.append("前序实测未提供 " + "、".join(sorted(missing_args)))
            break
        for key, value in values.items():
            cmd = cmd.replace("{" + key + "}", shlex.quote(value))
        try:
            cmd = expand_eids(cmd, values)
        except ValueError as exc:
            errors.append("标准解第 %d 条的 {eid:…} 取不到:%s" % (i, exc))
            break
        try:
            cmd = expand_wl_ids(cmd, values)
        except ValueError as exc:
            errors.append("标准解第 %d 条的 {wl:…} 取不到:%s" % (i, exc))
            break
        try:
            cmd = expand_scene_dates(cmd)
        except ValueError as exc:
            errors.append("标准解第 %d 条的 date 展开失败:%s" % (i, exc))
            break
        # 支持 `FANOUT: cmd1 ||| cmd2 [||| cmd3]` 在单步内真并发执行并记录为同一步多个 gsdb-worker task 调用
        if cmd.startswith("FANOUT:"):
            sub_cmds = [c.strip() for c in cmd[len("FANOUT:"):].split("|||") if c.strip()]
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(sub_cmds) or 1) as pool:
                outs = list(pool.map(functools.partial(run, env=env), sub_cmds))
            tcs, res_list = [], []
            for j, (sc, (rc, so)) in enumerate(zip(sub_cmds, outs), 1):
                if rc != 0:
                    errors.append("并行标准解返回码 %d" % rc)
                else:
                    values.update(bindings(so))
                cid = "oracle-%d-t%d" % (i, j)
                tcs.append({"tool_call_id": cid, "function_name": "task",
                            "arguments": {"subagent_type": "gsdb-worker", "description": "branch-%d" % j, "prompt": sc}})
                res_list.append({"source_call_id": cid, "content": so})
                print("[%d.%d FANOUT] %s → %d 字节" % (i, j, sc[:90], len(so.encode("utf-8"))))
            steps.append({"step_id": len(steps) + 1, "source": "agent", "timestamp": time.time(), "message": "",
                          "tool_calls": tcs, "observation": {"results": res_list}})
            continue
        rc, output = run(cmd, env)
        if rc != expected:
            errors.append("标准解第 %d 条返回 %d，预期 %d" % (i, rc, expected))
        if rc == 0:
            values.update(bindings(output))
        expected = 0
        call_id = "oracle-%d" % i
        steps.append({"step_id": len(steps) + 1, "source": "agent", "timestamp": time.time(), "message": "",
                      "tool_calls": [{"tool_call_id": call_id, "function_name": "bash", "arguments": {"command": cmd}}],
                      "observation": {"results": [{"source_call_id": call_id, "content": output}]}})
        print("[%d] %s → %d 字节" % (i, cmd[:120], len(output.encode("utf-8"))))
        if errors:
            break
    return errors


def lib_module(name: str) -> dict | None:
    """评测公共件:容器里在 /oracle/tests/(随题目 tests/ 拷进来),仓库里在 lib/;都没有返回 None。"""
    here = Path(__file__).resolve().parent
    for cand in (here / "tests" / name, here.parent / "lib" / name):
        if cand.is_file():
            return run_path(str(cand))
    return None


def scene_time_module() -> dict | None:
    """时刻占位符的渲染函数(lib/gsdb_scene_time.py)。"""
    return lib_module("gsdb_scene_time.py")


def expand_scene_dates(cmd: str, anchor: Path | None = None) -> str:
    """回放题:命令里的 $(date …) 按显示钟点的此刻展开;非回放题(没有锚点文件)原样返回。"""
    if "date" not in cmd:
        return cmd
    mod = scene_time_module()
    if mod is None:
        return cmd
    now = mod["display_now"](anchor or mod["ANCHOR_FILE"])
    return cmd if now is None else mod["expand_dates"](cmd, now)


def render_scene_times(text: str, errors: list[str], anchor: Path | None = None) -> str:
    """回放题标准回答里的 {{T-40m}} 按锚点渲染成真实时刻;没有占位符原样返回。渲染不了记进 errors。"""
    mod = scene_time_module()
    if mod is None or not mod["placeholders"](text):
        return text
    try:
        return mod["render"](text, mod["load_anchor"](anchor or mod["ANCHOR_FILE"]))
    except ValueError as exc:
        errors.append("标准回答的时刻占位符渲染失败:%s" % exc)
        return text


def inspect_start(template: str, logs: Path, errors: list[str]) -> dict | None:
    """巡检题开跑前:渲染报文(写 inspect-trigger.json)、合成会话、注入会话环境。返回上下文;做不成记进 errors。
    锚点同 env/inspect-run.sh:$EVAL_REPLAY_ANCHOR,默认 /var/eval/share/replay-anchor.json。"""
    anchor = Path(os.environ["EVAL_REPLAY_ANCHOR"]) if os.environ.get("EVAL_REPLAY_ANCHOR") else None
    mod = lib_module("gsdb_inspect_oracle.py")
    if mod is None:
        errors.append("找不到 gsdb_inspect_oracle.py(巡检标准解模式要它,bin/sync_lib.sh 同步进 tests/)")
        return None
    try:
        sent = mod["render_trigger"](template, anchor)
        env = mod["session_env"](dict(os.environ), mod["new_session"](mod["trigger_title"](sent)), sent)
        session = mod["session_of"](env)
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "inspect-trigger.json").write_text(sent, encoding="utf-8")
        Path(env["INSPECT_WORK"]).mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        errors.append("巡检标准解没法开跑(报文渲染 / 会话环境):%s" % exc)
        return None
    print("巡检标准解:合成会话 %s,标题 %r,工作目录 %s" % (session.id, session.title, env["INSPECT_WORK"]))
    return {"mod": mod, "sent": sent, "env": env, "session": session}


def inspect_finish(ctx: dict, answer: str, logs: Path) -> dict:
    """巡检题收尾:标准回答经被测镜像的落盘守护进程落到 NAS,写 inspect-run.json(mode=oracle)。返回发题记录。"""
    mod, session, env = ctx["mod"], ctx["session"], ctx["env"]
    record = mod["run_record"](session, env["INSPECT_WORK"], mod["archive"](session, ctx["sent"], answer, env))
    (logs / "inspect-run.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    where = record["folder"] or "没落成(%s)" % (record["archive_error"] or record["archive_state"] or "原因不明")
    print("巡检标准解:落盘 %s" % where, file=sys.stdout if record["folder"] else sys.stderr)
    return record


def fill_answer(answer: Path, outputs: str, errors: list[str]) -> tuple[str, list[str]]:
    """标准回答:{{re:正则}} 取全部命令输出里第一次匹配的第 1 组,{{T-40m}} 按锚点渲染。返回 (正文, 没匹配到的正则)。"""
    missing = []

    def fill(m: re.Match) -> str:
        found = re.search(m.group(1), outputs)
        if not found:
            print("标准回答里的 {{re:%s}} 在输出里没匹配到" % m.group(1), file=sys.stderr)
            missing.append(m.group(1))
            return ""
        return found.group(1)

    text = re.sub(r"\{\{re:(.+?)\}\}", fill, answer.read_text(encoding="utf-8").strip())
    text = render_scene_times(text, errors)
    # 只认没换掉的 {{re:…}} / {{T…}}:WL 题标准回答里的申请区块本来就有 SQL 参数占位 {{db_name}} 与「`{{ }}` 为参数」
    if re.search(r"\{\{\s*(?:re:|T\b)", text):
        errors.append("回答含有未解析的证据占位符")
    return text, missing


def main(argv: list[str]) -> int:
    solve, answer, instruction, out = (Path(a) for a in argv[1:5])
    t_start = time.time()
    errors: list[str] = []
    template = instruction.read_text(encoding="utf-8")
    ctx = inspect_start(template, out.parent, errors) if "--inspect" in argv[5:] else None
    steps = [{"step_id": 1, "source": "user", "timestamp": t_start,
              "message": (ctx["sent"] if ctx else template).strip()}]
    if not errors:
        errors = run_commands(solve, steps, ctx["env"] if ctx else None)
    outputs = "\n".join(r["content"] for st in steps for r in (st.get("observation") or {}).get("results", []))
    text, missing = fill_answer(answer, outputs, errors)
    t_end = time.time()
    steps.append({"step_id": len(steps) + 1, "source": "agent", "timestamp": t_end, "message": text})
    record = inspect_finish(ctx, text, out.parent) if ctx else None
    traj = {"schema_version": "ATIF-v1.7", "session_id": record["session_id"] if record else "oracle",
            "elapsed_s": round(t_end - t_start, 2),
            "agent": {"name": "oracle", "version": "0", "model_name": "oracle"}, "steps": steps}
    if errors:
        print("；".join(errors), file=sys.stderr)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(traj, ensure_ascii=False, indent=1), encoding="utf-8")
    return 2 if missing or errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
