"""env/overlay_ws.py:评测用叠加镜像的比对、git 核对、构建上下文摆放与 OVERLAY.txt(只用标准库)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import importlib.util
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HARBOR = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # dataclass 要能按模块名找到自己
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


ow = _load("overlay_ws", HARBOR / "env" / "overlay_ws.py")
SKILLS, AGENTS, PLUGINS = ow.TREES
OPT_SKILLS = "/opt/agent/config/opencode/skills"
DATA_SKILLS = "/data/config/opencode/skills"


def _write(root: Path, rel: str, text: str, mode: int = 0o644) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    p.chmod(mode)
    return p


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.base, self.ws = self.root / "base", self.root / "ws"

    def tearDown(self):
        self._tmp.cleanup()


class TreeChangesTest(_TmpCase):
    def test_add_modify_delete_by_content(self):
        b, w = self.base / SKILLS.base, self.ws / SKILLS.ws
        for root in (b, w):
            _write(root, "common/same.py", "x = 1\n")
        _write(b, "common/VERSION", "1.6.0\n")
        _write(w, "common/VERSION", "1.6.1\n")
        _write(w, "gaussdb-health/scripts/asp_series.py", "new\n")
        _write(b, "gaussdb-vacuum/scripts/gone.py", "old\n")
        got = [(c.status, c.key) for c in ow.tree_changes(SKILLS, self.base, self.ws)]
        self.assertEqual(got, [("M", "skills:common/VERSION"),                  # 按键排序
                               ("A", "skills:gaussdb-health/scripts/asp_series.py"),
                               ("D", "skills:gaussdb-vacuum/scripts/gone.py")])

    def test_ignores_caches_install_marker_and_runtime_excluded_skills(self):
        b, w = self.base / SKILLS.base, self.ws / SKILLS.ws
        _write(b, "common/x.py", "same\n")
        _write(w, "common/x.py", "same\n")
        _write(w, "common/__pycache__/x.cpython-39.pyc", "bytes")
        _write(w, "common/y.pyc", "bytes")
        _write(w, ".installed-version", "1.6.1")
        _write(w, "gaussdb-kb-import/SKILL.md", "import skill")
        _write(w, "gaussdb-kb-init/SKILL.md", "init skill")
        _write(w, "gaussdb-x/.DS_Store", "mac")
        self.assertEqual(ow.tree_changes(SKILLS, self.base, self.ws), [])

    def test_single_file_tree(self):
        _write(self.base, AGENTS.base, "规范 1.6.0\n")
        _write(self.ws, AGENTS.ws, "规范 1.6.0\n")
        self.assertEqual(ow.tree_changes(AGENTS, self.base, self.ws), [])
        _write(self.ws, AGENTS.ws, "规范 1.6.1\n")
        got = ow.tree_changes(AGENTS, self.base, self.ws)
        self.assertEqual([(c.status, c.key) for c in got], [("M", "AGENTS.md")])


class GitKeyTest(unittest.TestCase):
    def test_paths_map_to_installed_trees(self):
        cases = {
            "agent/common/triage/budget.py": "skills:common/triage/budget.py",
            "agent/scripts/registry/health/standby_replay.yaml": "skills:scripts/registry/health/standby_replay.yaml",
            "agent/skills/gaussdb-health/SKILL.md": "skills:gaussdb-health/SKILL.md",
            "agent/AGENTS.md": "AGENTS.md",
            "docker/opencode-plugins/diagnosis-turn.js": "plugins:diagnosis-turn.js",
        }
        for path, key in cases.items():
            self.assertEqual(ow.git_key(path), key, path)

    def test_paths_outside_the_image(self):
        for path in ("agent/skills/gaussdb-kb-import/SKILL.md", "agent/skills/gaussdb-kb-init/scripts/x.py",
                     "agent/tests/test_x.py", "agent/grmp_middleware/grmp_mock/app.py", "agent/AGENTS-kb-import.md",
                     "docker/tests/test_podctl.py", "agent/UPSTREAM"):
            self.assertIsNone(ow.git_key(path), path)
        self.assertEqual(ow.not_in_image_reason("agent/tests/test_x.py"), "单测")
        self.assertTrue(ow.not_in_image_reason("docker/podctl.py").startswith("其他"))


class CrossCheckTest(unittest.TestCase):
    CHANGES = [ow.Change("M", "skills", "common/VERSION"), ow.Change("A", "plugins", "tool-scope.js")]

    def test_consistent(self):
        git = ["agent/common/VERSION", "docker/opencode-plugins/tool-scope.js", "agent/tests/test_x.py",
               "agent/skills/gaussdb-wdr/SKILL.md", "agent/common/__pycache__/x.pyc"]
        unexplained, same, skipped = ow.cross_check(self.CHANGES, git)
        self.assertEqual(unexplained, [])
        self.assertEqual(same, ["agent/skills/gaussdb-wdr/SKILL.md"])    # git 改了、装出来与镜像相同
        self.assertEqual(skipped, {"单测": ["agent/tests/test_x.py"]})

    def test_image_diff_missing_from_git_is_unexplained(self):
        unexplained, _, _ = ow.cross_check(self.CHANGES, ["agent/common/VERSION"])
        self.assertEqual(unexplained, ["plugins:tool-scope.js"])


class StageTest(_TmpCase):
    def test_files_go_to_every_target_with_modes(self):
        w = self.ws
        _write(w, "skills/common/VERSION", "1.6.1\n", 0o600)               # 编辑器写成 0600 也按 0644 进镜像
        _write(w, "skills/gaussdb-health/scripts/health.py", "#!/usr/bin/env python3\n", 0o700)
        _write(w, "AGENTS.md", "规范\n")
        _write(w, "opencode-plugins/tool-scope.js", "js\n")
        changes = [ow.Change("M", "skills", "common/VERSION"), ow.Change("M", "skills", "gaussdb-health/scripts/health.py"),
                   ow.Change("M", "AGENTS.md", ""), ow.Change("A", "plugins", "tool-scope.js"),
                   ow.Change("D", "skills", "gaussdb-vacuum/scripts/gone.py")]
        out = self.root / "ctx"
        deleted = ow.stage(changes, w, out)
        rootfs = out / "rootfs"
        for top in (OPT_SKILLS, DATA_SKILLS):
            self.assertEqual(_mode(rootfs / (top.lstrip("/") + "/common/VERSION")), 0o644)
            self.assertEqual(_mode(rootfs / (top.lstrip("/") + "/gaussdb-health/scripts/health.py")), 0o755)
        self.assertTrue((rootfs / "opt/agent/config/opencode/AGENTS.md").is_file())
        self.assertTrue((rootfs / "data/config/opencode/AGENTS.md").is_file())
        self.assertTrue((rootfs / "opt/agent/opencode-plugins/tool-scope.js").is_file())
        self.assertFalse((rootfs / "data/agent").exists())                  # 插件只在 /opt
        self.assertEqual(deleted, [OPT_SKILLS + "/gaussdb-vacuum/scripts/gone.py",
                                   DATA_SKILLS + "/gaussdb-vacuum/scripts/gone.py"])
        self.assertTrue((rootfs / "opt/eval").is_dir())
        dirs = [d for d in [rootfs, *rootfs.rglob("*")] if d.is_dir()]
        self.assertTrue(dirs and all(_mode(d) == 0o755 for d in dirs))


META = {"tag": "gsdb-eval-runtime:v1.6.1-ws", "base_image": "gsdb-eval-runtime:v1.6.0",
        "product_image": "gaussdb-agent-runtime:agent-v1.6.0-oc1.18.27", "since": "4450252",
        "built_at": "2026-12-08 10:00:00", "git": "分支 x,HEAD abc"}


class OverlayTextTest(unittest.TestCase):
    def test_lists_files_targets_and_skipped(self):
        changes = [ow.Change("A", "skills", "common/role_settings.py"), ow.Change("M", "AGENTS.md", ""),
                   ow.Change("D", "plugins", "old.js")]
        text = ow.overlay_text(changes, META, ([], ["agent/skills/gaussdb-wdr/SKILL.md"], {"单测": ["agent/tests/a.py"]}))
        self.assertIn("标签:gsdb-eval-runtime:v1.6.1-ws", text)
        self.assertIn("产品镜像 gaussdb-agent-runtime:agent-v1.6.0-oc1.18.27", text)
        self.assertIn("叠加 3 个文件(新增 1、修改 1、删除 1)", text)
        self.assertIn("  A skills:common/role_settings.py → %s/common/role_settings.py、%s/common/role_settings.py"
                      % (OPT_SKILLS, DATA_SKILLS), text)
        self.assertIn("  D plugins:old.js → /opt/agent/opencode-plugins/old.js", text)
        self.assertIn("单测:1 个,如 agent/tests/a.py", text)
        self.assertIn("agent/skills/gaussdb-wdr/SKILL.md", text)
        self.assertNotIn("git 里没有", text)

    def test_empty_skipped_says_none(self):
        text = ow.overlay_text([ow.Change("M", "AGENTS.md", "")], META, ([], [], {}))
        self.assertIn("没有叠):\n  无\n", text)


class MainTest(_TmpCase):
    def _trees(self):
        _write(self.base, SKILLS.base + "/common/VERSION", "1.6.0\n")
        _write(self.ws, SKILLS.ws + "/common/VERSION", "1.6.1\n")
        _write(self.base, AGENTS.base, "同\n")
        _write(self.ws, AGENTS.ws, "同\n")

    def _run(self, git_paths):
        argv = ["--base", str(self.base), "--ws", str(self.ws), "--out", str(self.root / "ctx"),
                "--repo", str(self.root), "--product-image", "p", "--base-image", "b", "--tag", "t"]
        with mock.patch.object(ow, "git_state", return_value=("摘要", git_paths)), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            return ow.main(argv)

    def test_writes_overlay_and_deleted_list(self):
        self._trees()
        self.assertEqual(self._run(["agent/common/VERSION"]), 0)
        evaldir = self.root / "ctx/rootfs/opt/eval"
        self.assertIn("M skills:common/VERSION", (evaldir / "OVERLAY.txt").read_text(encoding="utf-8"))
        self.assertEqual((evaldir / "overlay-deleted.txt").read_text(encoding="utf-8"), "")

    def test_refuses_when_image_diff_is_not_in_git(self):
        self._trees()
        self.assertEqual(self._run([]), 1)
        self.assertFalse((self.root / "ctx").exists())

    def test_refuses_when_nothing_differs(self):
        _write(self.base, AGENTS.base, "同\n")
        _write(self.ws, AGENTS.ws, "同\n")
        self.assertEqual(self._run([]), 1)


if __name__ == "__main__":
    unittest.main()
