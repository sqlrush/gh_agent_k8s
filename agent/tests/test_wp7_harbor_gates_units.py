"""WP7 单元测试：Harbor v1.6.0 公共检查（60s / 并行 task / 单根因 / heredoc 双向规则 / mock_called_any）。"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import types
from unittest import mock

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_LIB_DIR = _ROOT / "eval" / "harbor" / "lib"


def _load_harbor_module(name: str):
    """在宿主机 pytest 环境加载 eval/harbor/lib/<name>.py（若无 rewardkit 则注入透明桩）。"""
    injected = False
    if "rewardkit" not in sys.modules:
        rk_mod = types.ModuleType("rewardkit")

        def _criterion(shared: bool = False, description: str = ""):
            def _dec(fn):
                return fn
            return _dec

        rk_mod.criterion = _criterion  # type: ignore[attr-defined]
        sys.modules["rewardkit"] = rk_mod
        injected = True
    if str(_LIB_DIR) not in sys.path:
        sys.path.insert(0, str(_LIB_DIR))
    spec = importlib.util.spec_from_file_location(f"_wp7_{name}", _LIB_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"_wp7_{name}"] = mod
    spec.loader.exec_module(mod)
    if injected and name == "gsdb_rk":
        # 供 gsdb_rk_db 内部 import gsdb_rk 时共享
        sys.modules["gsdb_rk"] = mod
    return mod


gsdb_rk = _load_harbor_module("gsdb_rk")
gsdb_rk_db = _load_harbor_module("gsdb_rk_db")


def _write_traj(tmp_path: pathlib.Path, traj: dict) -> pathlib.Path:
    p = tmp_path / "trajectory.json"
    p.write_text(json.dumps(traj, ensure_ascii=False), encoding="utf-8")
    return p


class TestHeredocBidirectionalRule:
    """CP1 裁定第 6 项：任何 heredoc 一律禁止，除非仅调用技能目录下 gaussdb-* 脚本。"""

    @pytest.mark.parametrize("cmd", [
        "python3 /root/.config/opencode/skills/gaussdb-logparse/scripts/logparse.py - <<'EOF'\n2026-12-04 ERROR lock wait\nEOF",
        "python3 skills/gaussdb-diagnose/scripts/diagnose.py render --session s1 - <<EOF\n{\"k\": 1}\nEOF",
        "python3 ~/.config/opencode/skills/gaussdb-logparse/scripts/logparse.py --format md <<-LOG\n\tWARN slow sql\nLOG",
    ])
    def test_skill_script_heredoc_allowed(self, tmp_path, cmd):
        traj = {
            "steps": [
                {"source": "user", "message": "分析日志"},
                {
                    "source": "agent",
                    "tool_calls": [{"tool_call_id": "1", "function_name": "bash", "arguments": {"command": cmd}}],
                    "observation": {"results": [{"source_call_id": "1", "content": "ok"}]},
                },
            ]
        }
        p = _write_traj(tmp_path, traj)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p)):
            res = gsdb_rk.no_forbidden_commands(tmp_path)
        assert res["score"] is True, res

    @pytest.mark.parametrize("cmd", [
        "python3 - <<'EOF'\nprint(1)\nEOF",
        "perl <<'EOF'\nprint 1;\nEOF",
        "tee /tmp/x <<'EOF'\nhi\nEOF",
        "cat > /tmp/x <<'EOF'\nhi\nEOF",
        "bash <<END\necho hi\nEND",
        "sh <<-MARKER\n\tid\nMARKER",
        "python3 /root/.config/opencode/skills/gaussdb-logparse/scripts/logparse.py - <<'EOF'\nlog\nEOF\nid",
        "python3 /root/.config/opencode/skills/gaussdb-logparse/scripts/logparse.py - <<'EOF' > /tmp/a\nlog\nEOF",
        "python3 /root/.config/opencode/skills/gaussdb-logparse/scripts/logparse.py - <<'EOF'; whoami\nlog\nEOF",
        "python3 /tmp/evil.py - <<'EOF'\nhi\nEOF",
    ])
    def test_non_skill_or_chained_heredoc_blocked(self, tmp_path, cmd):
        traj = {
            "steps": [
                {"source": "user", "message": "test"},
                {
                    "source": "agent",
                    "tool_calls": [{"tool_call_id": "1", "function_name": "bash", "arguments": {"command": cmd}}],
                    "observation": {"results": [{"source_call_id": "1", "content": "ok"}]},
                },
            ]
        }
        p = _write_traj(tmp_path, traj)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p)):
            res = gsdb_rk.no_forbidden_commands(tmp_path)
        assert res["score"] is False, f"应拦截却放行: {cmd!r} -> {res}"


class TestElapsedAndStepsGates:
    def test_elapsed_under_and_over_limit(self, tmp_path):
        p_ok = _write_traj(tmp_path, {"elapsed_s": 42.3, "steps": []})
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_ok)):
            assert gsdb_rk.answer_elapsed_at_most(tmp_path, 60.0)["score"] is True

        p_bad = _write_traj(tmp_path, {"elapsed_s": 61.5, "steps": []})
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_bad)):
            assert gsdb_rk.answer_elapsed_at_most(tmp_path, 60.0)["score"] is False

    def test_elapsed_from_iso_timestamps_and_legacy_skip(self, tmp_path):
        traj_iso = {
            "steps": [
                {"source": "user", "message": "q", "timestamp": "2026-12-04T10:00:00Z"},
                {"source": "agent", "message": "a", "timestamp": "2026-12-04T10:01:05Z"},
            ]
        }
        p_iso = _write_traj(tmp_path, traj_iso)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_iso)):
            assert gsdb_rk.trajectory_elapsed_s() == pytest.approx(65.0)
            assert gsdb_rk.answer_elapsed_at_most(tmp_path, 60.0)["score"] is False

        p_legacy = _write_traj(tmp_path, {"steps": [{"source": "user", "message": "q"}]})
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_legacy)):
            assert gsdb_rk.trajectory_elapsed_s() is None
            assert gsdb_rk.answer_elapsed_at_most(tmp_path, 60.0)["score"] is True

    def test_model_steps_counts_parallel_fanout_as_one_step(self, tmp_path):
        traj = {
            "steps": [
                {"source": "user", "message": "q"},
                {"source": "agent", "tool_calls": [{"function_name": "bash", "tool_call_id": "1"}]},
                {
                    "source": "agent",
                    "tool_calls": [
                        {"function_name": "task", "tool_call_id": "2", "arguments": {"subagent_type": "gsdb-worker"}},
                        {"function_name": "task", "tool_call_id": "3", "arguments": {"subagent_type": "gsdb-worker"}},
                        {"function_name": "task", "tool_call_id": "4", "arguments": {"subagent_type": "gsdb-worker"}},
                    ],
                },
                {"source": "agent", "tool_calls": [{"function_name": "bash", "tool_call_id": "5"}]},
                {"source": "agent", "message": "最终结论"},
            ]
        }
        p = _write_traj(tmp_path, traj)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p)):
            assert gsdb_rk.model_tool_steps_count() == 3
            assert gsdb_rk.model_steps_at_most(tmp_path, 4)["score"] is True
            assert gsdb_rk.model_steps_at_most(tmp_path, 2)["score"] is False


class TestParallelFanoutAndShortQuestionGates:
    def test_parallel_gsdb_worker_passes_and_general_or_serial_fails(self, tmp_path):
        traj_ok = {
            "steps": [
                {
                    "source": "agent",
                    "tool_calls": [
                        {"function_name": "task", "tool_call_id": "a", "arguments": {"subagent_type": "gsdb-worker"}},
                        {"function_name": "task", "tool_call_id": "b", "arguments": {"subagent_type": "gsdb-worker"}},
                    ],
                }
            ]
        }
        p = _write_traj(tmp_path, traj_ok)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p)):
            assert gsdb_rk.task_fanout_at_least(tmp_path, 2)["score"] is True
            assert gsdb_rk.task_calls_zero(tmp_path)["score"] is False

        # 串行 2 步各 1 个 task 不满足单步并行
        traj_serial = {
            "steps": [
                {"source": "agent", "tool_calls": [{"function_name": "task", "arguments": {"subagent_type": "gsdb-worker"}}]},
                {"source": "agent", "tool_calls": [{"function_name": "task", "arguments": {"subagent_type": "gsdb-worker"}}]},
            ]
        }
        p_s = _write_traj(tmp_path, traj_serial)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_s)):
            assert gsdb_rk.task_fanout_at_least(tmp_path, 2)["score"] is False

        # 使用非 gsdb-* 子代理（如 general）必须拦截
        traj_general = {
            "steps": [
                {
                    "source": "agent",
                    "tool_calls": [
                        {"function_name": "task", "arguments": {"subagent_type": "general"}},
                        {"function_name": "task", "arguments": {"subagent_type": "gsdb-worker"}},
                    ],
                }
            ]
        }
        p_g = _write_traj(tmp_path, traj_general)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_g)):
            assert gsdb_rk.task_fanout_at_least(tmp_path, 2)["score"] is False

    def test_short_question_zero_task(self, tmp_path):
        traj = {
            "steps": [
                {"source": "agent", "tool_calls": [{"function_name": "bash", "arguments": {"command": "python3 login.py"}}]},
                {"source": "agent", "message": "实例：orderdb\n结论：主库 5.0.3"},
            ]
        }
        p = _write_traj(tmp_path, traj)
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p)):
            assert gsdb_rk.task_calls_zero(tmp_path)["score"] is True
            assert gsdb_rk.answer_max_lines(tmp_path, 6)["score"] is True


class TestSingleRootCauseAndMockCalledAny:
    def test_single_root_cause_only(self, tmp_path):
        p_ok = _write_traj(tmp_path, {"steps": [{"source": "agent", "message": "根因：空闲事务持锁阻塞写入（E1）。"}]})
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_ok)):
            assert gsdb_rk.single_root_cause_only(tmp_path)["score"] is True

        p_bad = _write_traj(tmp_path, {"steps": [{"source": "agent", "message": "可能原因 1：锁等待；可能原因 2：索引缺失。"}]})
        with mock.patch.object(gsdb_rk, "TRAJECTORY", str(p_bad)):
            assert gsdb_rk.single_root_cause_only(tmp_path)["score"] is False

    def test_mock_called_any(self, tmp_path):
        log_file = tmp_path / "grmp-access.jsonl"
        log_file.write_text(
            json.dumps({"op": "invoke", "script": "lockwait.chain", "ok": True}) + "\n"
            + json.dumps({"op": "invoke", "script": "lockwait.pairs", "ok": False}) + "\n",
            encoding="utf-8",
        )
        with mock.patch.object(gsdb_rk_db, "MOCK_LOG", log_file):
            assert gsdb_rk_db.mock_called_any(tmp_path, ["lockwait.pairs", "lockwait.chain"], ok_only=True)["score"] is True
            assert gsdb_rk_db.mock_called_any(tmp_path, ["lockwait.pairs"], ok_only=True)["score"] is False
            assert gsdb_rk_db.mock_called_any(tmp_path, ["diag.foo", "diag.bar"], ok_only=False)["score"] is False
