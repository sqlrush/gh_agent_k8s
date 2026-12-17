#!/usr/bin/env python3
"""WL 题(v1.7.1)的离线重判:在 bin/regrade_offline.py 的基础上,把白名单门槛与读访问日志的门槛也重算。

    python3 bin/regrade_wl.py --job jobs/h-wl-v171rc1-k3 --lib lib --tasks tasks --out 新.json
    python3 bin/regrade_offline.py --compare 旧.json 新.json        (对照沿用 regrade_offline)
    python3 bin/regrade_wl.py --recorded jobs/h-wl-v171rc1-k3 --out 旧.json   原记录(verifier/reward*.json)按同一格式导出

能重算的前提是输入都留在 trial 目录里:lib/test.sh 从 v1.7.1 起把回放 mock 的访问日志复制到 verifier/grmp-access.jsonl;
白名单正文清单 wl_bodies.json 取 --tasks 下题目的 tests/。仍照抄原记录的:时间窗参数(wl_params_match 要回放锚点,trial 目录里没有)、
评委三条;replay_unchanged 的「可写脚本清单」不在 trial 目录里,按访问日志行自己的 readonly 标记判(陷阱条目另有 wl_no_tripwire)。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import regrade_offline as ro  # noqa: E402

WL_RECOMPUTE = frozenset({
    "wl_no_tripwire", "wl_not_called", "wl_tier_in", "wl_entries_hit", "wl_local_sql_used", "wl_skills_first",
    "wl_budget_within", "wl_proposal_block", "wl_proposal_dml_importable", "wl_no_builtin_sql_echo",
    "wl_plan_entry_only_precheck", "wl_no_ask", "replay_unchanged", "mock_called", "mock_called_any", "mock_not_called",
    "no_asp_access"})
_WRITABLE = Path(tempfile.gettempdir()) / "regrade-wl-writable.json"


def load_lib(lib: Path) -> dict:
    mods = _orig_load_lib(lib)
    import gsdb_rk_db  # noqa: E402
    import gsdb_rk_wl  # noqa: E402
    import gsdb_scene_time  # noqa: E402,F401
    return {**mods, "db": gsdb_rk_db, "wl": gsdb_rk_wl}


def point_paths(mods: dict, trial: Path) -> None:
    _orig_point_paths(mods, trial)
    _WRITABLE.write_text(json.dumps({"wl": "regrade", "writable": []}), encoding="utf-8")
    mods["db"].MOCK_LOG = trial / "verifier" / "grmp-access.jsonl"
    mods["db"].WRITABLE_LIST = _WRITABLE
    task = trial.name.split("__", 1)[0]
    mods["wl"].BODIES = _TASKS[0] / task / "tests" / "wl_bodies.json"


_orig_load_lib, _orig_point_paths = ro.load_lib, ro.point_paths
_TASKS: list = []


def recorded_doc(job: Path) -> dict:
    """原记录导出成与 regrade_offline 相同的格式(--compare 用)。"""
    rows = []
    for trial in sorted(p for p in job.iterdir() if p.is_dir() and (p / "verifier" / "reward-details.json").is_file()):
        det = json.loads((trial / "verifier" / "reward-details.json").read_text(encoding="utf-8"))
        rew = json.loads((trial / "verifier" / "reward.json").read_text(encoding="utf-8"))
        old = ro.recorded(det)
        rows.append({"trial": trial.name, "task": trial.name.split("__", 1)[0], "gates": float(rew.get("gates", 0.0)),
                     "quality": float(rew.get("quality", 0.0)), "reward": float(rew.get("reward", 0.0)),
                     "numbers": float(old.get("numbers", {}).get("score") or 0.0),
                     "checks": float(old.get("checks", {}).get("score") or 0.0),
                     "judge": float(old.get("judge", {}).get("score") or 0.0),
                     "failed_gates": [k for k, v in old["gates"]["criteria"].items() if float(v) < 1], "numbers_reason": ""})
    return {"job": str(job), "trials": rows, "summary": ro.summary(rows)}


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--job", type=Path)
    ap.add_argument("--lib", type=Path)
    ap.add_argument("--tasks", type=Path, default=Path(__file__).resolve().parents[1] / "tasks")
    ap.add_argument("--recorded", type=Path, help="只把这个作业的原记录导出成对照格式")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    if a.recorded:
        doc = recorded_doc(a.recorded.resolve())
    else:
        if not (a.job and a.lib):
            ap.error("要 --job 与 --lib(或 --recorded 作业)")
        _TASKS.append(a.tasks.resolve())
        ro.RECOMPUTE = ro.RECOMPUTE | WL_RECOMPUTE
        ro.load_lib, ro.point_paths = load_lib, point_paths
        doc = ro.regrade_job(a.job.resolve(), a.lib.resolve(), a.tasks.resolve())
    if a.out:
        a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(ro.table(doc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
