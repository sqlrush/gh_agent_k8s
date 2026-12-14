"""bin/summarize.py 的巡检一节(v1.7.0,设计《巡检评测题》§4.3 与 §6 的交付门槛)。只用标准库,只读结果文件。

巡检题的硬门槛名字固定(bin/scene_inspect.py 的 GATE_NAMES,gates/checks.py 里 name=…),这里按名字从
reward-details.json 的 gates 一维取每个 trial 的结果,再汇总:

  门槛通过率        gates 全过的 trial / 巡检 trial
  状态与级别准确率  inspect_status + inspect_top_severity 通过的次数 / 这两项的总次数
  告警核实准确率    inspect_alert_verdict 通过 / 总次数(L0 变体期望 n/a,同样计入)
  L0 与原题得分比   H-<题号>-L0 与 H-<题号> 各自 reward 的均值之比,交付门槛每组 ≥ 0.9
  零反问率          inspect_no_ask 通过 / 巡检 trial
  落盘完整率        inspect_nas_report 通过 / 巡检 trial
"""
from __future__ import annotations

from typing import Any

GATES = {"no_ask": "inspect_no_ask", "nas_report": "inspect_nas_report", "status": "inspect_status",
         "top_severity": "inspect_top_severity", "alert_verdict": "inspect_alert_verdict",
         "unchecked": "inspect_unchecked"}
L0_SUFFIX = "-L0"
L0_RATIO_MIN = 0.9


def gate_values(details: Any) -> dict[str, float]:
    """reward-details.json 的 gates 一维 → {评分项名: 分值}(嵌套的分组一并展开,同名取后者)。"""
    out: dict[str, float] = {}

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for c in node.get("criteria") or []:
            if isinstance(c, dict) and isinstance(c.get("name"), str):
                out[c["name"]] = float(c.get("value") or 0.0)
        for comp in node.get("components") or []:
            if isinstance(comp, dict):
                walk(comp.get("detail"))

    walk((details or {}).get("gates") if isinstance(details, dict) else None)
    return out


def trial_inspect(details: Any, gates: Any) -> dict | None:
    """一个 trial 的巡检门槛结果;不是巡检题(没有零反问 / 落盘两项)返回 None。没登记的项记 None。"""
    values = gate_values(details)
    if GATES["no_ask"] not in values and GATES["nas_report"] not in values:
        return None
    out: dict[str, Any] = {key: (values[name] >= 1.0 if name in values else None) for key, name in GATES.items()}
    out["gates_pass"] = gates is not None and float(gates) >= 1.0
    return out


def _rate(flags: list) -> dict:
    seen = [f for f in flags if f is not None]
    passed = sum(1 for f in seen if f)
    return {"passed": passed, "total": len(seen), "rate": round(passed / len(seen), 4) if seen else None}


def _mean(values: list) -> float | None:
    seen = [float(v) for v in values if v is not None]
    return round(sum(seen) / len(seen), 4) if seen else None


def l0_pairs(rows: list[dict]) -> list[dict]:
    """L0 变体与原题配对(按题名去掉 -L0 后缀),各取 reward 均值之比。"""
    by_task: dict[str, list] = {}
    for r in rows:
        by_task.setdefault(str(r.get("task")), []).append(r.get("reward"))
    out = []
    for task in sorted(t for t in by_task if t.endswith(L0_SUFFIX)):
        base = task[: -len(L0_SUFFIX)]
        v_mean, b_mean = _mean(by_task[task]), _mean(by_task.get(base, []))
        ratio = round(v_mean / b_mean, 4) if v_mean is not None and b_mean else None
        out.append({"variant": task, "base": base, "variant_mean": v_mean, "base_mean": b_mean, "ratio": ratio,
                    "ok": ratio is not None and ratio >= L0_RATIO_MIN})
    return out


def summary(rows: list[dict]) -> dict | None:
    """巡检 trial 的汇总;作业里没有巡检题返回 None。"""
    trials = [r for r in rows if r.get("inspect")]
    if not trials:
        return None
    flags = [r["inspect"] for r in trials]
    return {
        "trials": len(trials),
        "gate_pass": _rate([f["gates_pass"] for f in flags]),
        "status_and_severity": _rate([f["status"] for f in flags] + [f["top_severity"] for f in flags]),
        "alert_verdict": _rate([f["alert_verdict"] for f in flags]),
        "zero_ask": _rate([f["no_ask"] for f in flags]),
        "nas_report": _rate([f["nas_report"] for f in flags]),
        "l0": l0_pairs(trials),
    }


def _pct(rate: dict) -> str:
    if rate["rate"] is None:
        return "—(没有这一项)"
    return "%.1f%%(%d/%d)" % (rate["rate"] * 100, rate["passed"], rate["total"])


def lines(s: dict) -> list[str]:
    """文字版的巡检一节。"""
    out = ["== 巡检(%d 个 trial)" % s["trials"],
           "   门槛通过率 %s" % _pct(s["gate_pass"]),
           "   状态与级别准确率 %s;告警核实准确率 %s" % (_pct(s["status_and_severity"]), _pct(s["alert_verdict"])),
           "   零反问率 %s;落盘完整率 %s" % (_pct(s["zero_ask"]), _pct(s["nas_report"]))]
    for p in s["l0"]:
        ratio = "—" if p["ratio"] is None else "%.2f" % p["ratio"]
        out.append("   L0 得分比 %s ÷ %s = %s(%s ÷ %s)%s" % (p["variant"], p["base"], ratio, p["variant_mean"],
                                                          p["base_mean"], "" if p["ok"] else ",未达 %.0f%%" % (L0_RATIO_MIN * 100)))
    return out
