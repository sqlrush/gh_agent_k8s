#!/usr/bin/env python3
"""离线重判(不起容器、不调模型、不花钱):按指定的判分库重算一个作业里每个 trial 的门槛、程序软检查与数字核对。

    python3 bin/regrade_offline.py --job jobs/h-ins-v170rc13-k3 --lib lib --tasks tasks --out 新.json
    python3 bin/regrade_offline.py --job jobs/h-ins-v170rc13-k3 --lib ../../../release-e2e/v170/ht/lib-rc13 \\
        --tasks ../../../release-e2e/v170/ht/tasks-tests-rc13 --out 旧.json
    python3 bin/regrade_offline.py --compare 旧.json 新.json            两套结果逐 trial 对照 + 汇总

一个进程只装一套判分库(两套同名模块不能同时在 sys.modules 里),新旧各跑一次,再 --compare。
判据文件会把题目的 tests/ 插进 sys.path,执行完即还原,保证延迟 import 也取 --lib;结果 JSON 的 stray_modules 应为空。
  * 判据定义:--tasks 下的 <题>/tests/gates/checks.py、<题>/tests/quality/checks.py,数字核对用 --lib 下的 quality/numbers.py;
    rewardkit 换成只登记不执行的桩,逐条拿到「判据函数 + 参数」;
  * 重算的(输入都留在 trial 目录里:agent/trajectory.json、agent/opencode/…/opencode.db、agent/inspect-run.json):
    RECOMPUTE 里的判据 —— 回答里要提到 / 不能出现的、不泄露、字数、零反问、用时、拦截次数、数字核对;
  * 照抄 verifier/reward-details.json 原值的:要容器现场的(中间件访问日志、NAS 落盘、status.json、库侧审计……)与评委三条;
  * reward = 门槛全过 ? 质量 : 0,质量 = 各组件(checks / judge / numbers)按原记录的权重加权平均,组件内按判据权重平均。
"""
from __future__ import annotations

import argparse
import json
import sys
import types
from pathlib import Path

RECOMPUTE = frozenset({
    "answer_min_chars", "answer_mentions", "answer_matches", "answer_no_leak", "no_asserted_match", "answer_absent",
    "answer_has_no_system_sql", "answer_phrase_count", "answer_starts_with_any", "answer_head_absent", "answer_patterns",
    "inspect_no_ask", "answer_numbers_in_tool_outputs", "blocked_calls_at_most", "answer_elapsed_at_most",
    "natural_answer_structure", "no_internal_diagnostic_codes"})
GROUPS = (("gates", "tests/gates/checks.py"), ("checks", "tests/quality/checks.py"))


# ---------------------------------------------------------------- rewardkit 桩:只登记
def install_stub() -> list:
    registry: list = []
    stub = types.ModuleType("rewardkit")

    def criterion(fn=None, **_meta):
        def deco(f):
            def register(*args, **kwargs):
                name, weight = kwargs.pop("name", None), kwargs.pop("weight", 1.0)
                registry.append({"fname": f.__name__, "fn": f, "args": args, "kwargs": kwargs,
                                 "name": name or default_name(f.__name__, args, kwargs), "weight": float(weight)})
            setattr(stub, f.__name__, register)
            return f
        return deco(fn) if callable(fn) else deco

    stub.criterion = criterion
    sys.modules["rewardkit"] = stub
    return registry


def default_name(fname: str, args: tuple, kwargs: dict) -> str:
    """rewardkit 的默认命名:函数名,有参数时接「:参数」(answer_min_chars:20、no_asp_access:replay)。"""
    values = [str(a) for a in args] + [str(v) for v in kwargs.values()]
    return fname + (":" + ",".join(values) if values else "")


def load_lib(lib: Path) -> dict:
    sys.path.insert(0, str(lib))
    import gsdb_rk  # noqa: E402
    import gsdb_rk_db  # noqa: E402,F401
    import gsdb_rk_inspect  # noqa: E402
    return {"rk": gsdb_rk, "rki": gsdb_rk_inspect}


def collect(source: Path, registry: list) -> list:
    """执行一份 checks.py / numbers.py,返回它登记的判据。

    checks.py 会把自己的 tests/ 插到 sys.path 最前;不还原的话,判据里延迟 import 的模块(数字核对的
    gsdb_number_sources、gsdb_numeric_quality …)会取到题目目录里的副本而不是 --lib(rc14 重判踩过)。"""
    start = len(registry)
    saved = list(sys.path)
    code = compile(source.read_text(encoding="utf-8"), str(source), "exec")
    try:
        exec(code, {"__name__": "_regrade_checks", "__file__": str(source)})  # noqa: S102  评测自己生成的检查文件
    finally:
        sys.path[:] = saved
    return registry[start:]


def stray_modules(lib: Path) -> list:
    """已装入的 gsdb_* 模块里不是从 --lib 取的(名字 → 文件);应为空。"""
    root = lib.resolve()

    def outside(mod) -> bool:
        path = getattr(mod, "__file__", None)
        return not path or not Path(path).resolve().is_relative_to(root)     # macOS 的 /var → /private/var 也按真路径比
    return sorted("%s=%s" % (name, getattr(mod, "__file__", "")) for name, mod in list(sys.modules.items())
                  if name.startswith("gsdb_") and outside(mod))


# ---------------------------------------------------------------- 一个 trial
def recorded(details: dict) -> dict:
    """reward-details.json → {组: {"weight", "score", "criteria": {名字: 值}}}。"""
    out = {"gates": {"weight": 1.0, "score": details["gates"]["score"],
                     "criteria": {c["name"]: c.get("value") or 0.0 for c in details["gates"]["criteria"]}}}
    for comp in details.get("quality", {}).get("components", []):
        det = comp.get("detail") or {}
        out[comp["name"]] = {"weight": float(comp.get("weight") or 1.0), "score": det.get("score") or 0.0,
                             "criteria": {c["name"]: c.get("value") or 0.0 for c in det.get("criteria", [])}}
    return out


def lookup(before: dict, name: str):
    """原记录里这条判据的值:先按全名,再按前缀(rewardkit 记录时会把太长的名字截断)。"""
    if name in before:
        return before[name]
    return next((v for k, v in before.items() if len(k) >= 20 and name.startswith(k)), None)


def evaluate(entry: dict, old: dict, trial: Path) -> tuple[float, str, bool]:
    """(值, 理由, 是否重算)。RECOMPUTE 外的照抄原记录(按名字找;找不到记 0 并说明)。"""
    if entry["fname"] not in RECOMPUTE:
        value = lookup(old, entry["name"])
        return (float(value), "照抄原记录", False) if value is not None else (0.0, "原记录里找不到这条", False)
    try:
        res = entry["fn"](trial, *entry["args"], **entry["kwargs"])
    except Exception as exc:                                  # noqa: BLE001  一条判据出错不影响其他判据
        return 0.0, "重算出错:%s: %s" % (type(exc).__name__, exc), True
    res = res if isinstance(res, dict) else {"score": res}
    score = res.get("score")
    return (float(score) if isinstance(score, (int, float)) else 0.0), str(res.get("reasoning") or ""), True


def point_paths(mods: dict, trial: Path) -> None:
    agent = trial / "agent"
    mods["rk"].TRAJECTORY = str(agent / "trajectory.json")
    mods["rk"].OPENCODE_DB = str(agent / "opencode" / "xdg-data" / "opencode" / "opencode.db")
    mods["rki"].RUN_RECORD = agent / "inspect-run.json"
    mods["rki"].SENT_TRIGGER = agent / "inspect-trigger.json"


def regrade_trial(trial: Path, tasks: Path, lib: Path, mods: dict, registry: list) -> dict:
    task = trial.name.split("__", 1)[0]
    details = json.loads((trial / "verifier" / "reward-details.json").read_text(encoding="utf-8"))
    old = recorded(details)
    point_paths(mods, trial)
    groups = {g: collect(tasks / task / rel, registry) for g, rel in GROUPS}
    groups["numbers"] = collect(lib / "quality" / "numbers.py", registry)
    result = {"trial": trial.name, "task": task, "groups": {}}
    for group, entries in groups.items():
        before = old.get(group, {}).get("criteria", {})
        rows = []
        for e in entries:
            value, why, fresh = evaluate(e, before, trial)
            rows.append({"name": e["name"], "value": value, "weight": e["weight"], "recomputed": fresh,
                         "old": lookup(before, e["name"]), "reasoning": why[:300]})
        result["groups"][group] = rows
    return finish(result, old)


def finish(result: dict, old: dict) -> dict:
    g = result["groups"]
    gates_pass = all(r["value"] >= 1 for r in g["gates"])
    scores = {name: _mean(g[name]) for name in ("checks", "numbers")}
    scores["judge"] = float(old.get("judge", {}).get("score") or 0.0)
    weights = {name: old.get(name, {}).get("weight", 2.0 if name == "judge" else 1.0) for name in scores}
    quality = sum(scores[n] * weights[n] for n in scores) / (sum(weights.values()) or 1.0)
    result.update(gates=1.0 if gates_pass else 0.0, quality=round(quality, 4), reward=round(quality if gates_pass else 0.0, 4),
                  numbers=scores["numbers"], checks=scores["checks"], judge=scores["judge"],
                  failed_gates=[r["name"] for r in g["gates"] if r["value"] < 1],
                  numbers_reason=next((r["reasoning"] for r in g["numbers"] if r["value"] < 1), ""))
    return result


def _mean(rows: list) -> float:
    total = sum(r["weight"] for r in rows)
    return round(sum(r["value"] * r["weight"] for r in rows) / total, 4) if total else 1.0


def regrade_job(job: Path, lib: Path, tasks: Path) -> dict:
    registry = install_stub()
    mods = load_lib(lib)
    trials = sorted(p for p in job.iterdir() if p.is_dir() and (p / "verifier" / "reward-details.json").is_file())
    rows = [regrade_trial(t, tasks, lib, mods, registry) for t in trials]
    stray = stray_modules(lib)
    if stray:
        print("警告:以下模块不是从 --lib 取的,重判结果不可信:" + "、".join(stray), file=sys.stderr)
    return {"job": str(job), "lib": str(lib), "tasks": str(tasks), "trials": rows, "summary": summary(rows),
            "stray_modules": stray}


def summary(rows: list) -> dict:
    n = len(rows) or 1
    return {"trials": len(rows), "gates_pass": sum(r["gates"] >= 1 for r in rows),
            "numbers_pass": sum(r["numbers"] >= 1 for r in rows), "mean_reward": round(sum(r["reward"] for r in rows) / n, 4)}


# ---------------------------------------------------------------- 输出
def table(doc: dict) -> str:
    lines = ["| trial | 门槛 | 数字核对 | 程序检查 | 评委(照抄) | reward | 门槛没过的 / 数字没认的 |", "|---|---|---|---|---|---|---|"]
    for r in doc["trials"]:
        why = "、".join(r["failed_gates"])[:80] or r["numbers_reason"][:80]
        lines.append("| %s | %s | %s | %.2f | %.2f | %.3f | %s |" % (r["trial"], "过" if r["gates"] else "不过",
                     "过" if r["numbers"] >= 1 else "0", r["checks"], r["judge"], r["reward"], why))
    s = doc["summary"]
    lines.append("\n共 %d 次:门槛过 %d,数字核对过 %d,平均 reward %.4f" % (s["trials"], s["gates_pass"], s["numbers_pass"], s["mean_reward"]))
    return "\n".join(lines)


def compare(old: dict, new: dict) -> str:
    by_old = {r["trial"]: r for r in old["trials"]}
    lines = ["| trial | 门槛 旧→新 | 数字核对 旧→新 | reward 旧→新 |", "|---|---|---|---|"]
    for r in new["trials"]:
        o = by_old.get(r["trial"])
        if o is None:
            continue
        mark = "" if (o["gates"], o["numbers"], o["reward"]) == (r["gates"], r["numbers"], r["reward"]) else " ←"
        lines.append("| %s | %s→%s | %s→%s | %.3f→%.3f%s |" % (r["trial"], _ok(o["gates"]), _ok(r["gates"]),
                     _ok(o["numbers"]), _ok(r["numbers"]), o["reward"], r["reward"], mark))
    so, sn = old["summary"], new["summary"]
    lines.append("\n旧判分程序:门槛过 %d / %d,数字核对过 %d,平均 reward %.4f" % (so["gates_pass"], so["trials"], so["numbers_pass"], so["mean_reward"]))
    lines.append("新判分程序:门槛过 %d / %d,数字核对过 %d,平均 reward %.4f" % (sn["gates_pass"], sn["trials"], sn["numbers_pass"], sn["mean_reward"]))
    return "\n".join(lines)


def _ok(v: float) -> str:
    return "过" if v >= 1 else "不过"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--job", type=Path)
    ap.add_argument("--lib", type=Path)
    ap.add_argument("--tasks", type=Path, default=Path(__file__).resolve().parents[1] / "tasks")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--compare", nargs=2, type=Path, metavar=("旧.json", "新.json"))
    a = ap.parse_args(argv)
    if a.compare:
        print(compare(*(json.loads(p.read_text(encoding="utf-8")) for p in a.compare)))
        return 0
    if not (a.job and a.lib):
        ap.error("要 --job 与 --lib(或 --compare 旧.json 新.json)")
    doc = regrade_job(a.job.resolve(), a.lib.resolve(), a.tasks.resolve())
    if a.out:
        a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(table(doc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
