#!/usr/bin/env python3
"""评测用叠加镜像的构建上下文:把工作区技能与产品镜像实际文件逐一比较,只叠有差异的诊断链路文件。

只用于 Harbor 评测(env/build.sh runtime-ws 调用),不是发布物。三棵树(产品镜像里的位置 → 工作区安装产物):

    skills     /opt/agent/config/opencode/skills   ← install-opencode.sh --path-as /data/config/opencode/skills 的产物
               (common/、scripts/registry/、各技能目录;运行时只有 21 个,去掉 gaussdb-kb-import / gaussdb-kb-init)
    AGENTS.md  /opt/agent/config/opencode/AGENTS.md ← agent/AGENTS.md
    plugins    /opt/agent/opencode-plugins          ← docker/opencode-plugins

评测外壳(env/Dockerfile)建镜像时把 /opt/agent/config/opencode 整份拷到 /data/config/opencode(运行时读这份),
所以 skills 与 AGENTS.md 两处都要叠;插件按 podctl.OPENCODE_PLUGINS 的 file:///opt/agent/opencode-plugins/ 读,只叠一处。

    python3 env/overlay_ws.py --base <产品镜像拷出的根> --ws <工作区安装产物> --out <构建上下文> \\
        --repo <仓库根> --since 4450252 --product-image … --base-image … --tag …

输出:<out>/rootfs/ 下按镜像路径摆好的文件、<out>/rootfs/opt/eval/OVERLAY.txt(叠了什么、工作区 git 状态)、
有删除时 <out>/rootfs/opt/eval/overlay-deleted.txt。另与 git diff <since>..工作区 互相核对:镜像实测差异里有、
git 里没有的(镜像不是从 <since> 建的),或 git 里改了、属于诊断链路却没叠的,都打印出来,前者直接失败。
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

IGNORED_NAMES = frozenset({".installed-version", "__pycache__", ".DS_Store"})
IGNORED_SUFFIXES = (".pyc",)
RUNTIME_EXCLUDED_SKILLS = frozenset({"gaussdb-kb-import", "gaussdb-kb-init"})   # docker/Dockerfile 的 runtime 段删掉的


@dataclass(frozen=True)
class Tree:
    name: str
    base: str                       # 产品镜像里的位置(相对根,去掉开头的 /)
    ws: str                         # 工作区安装产物里的位置
    targets: tuple[str, ...]        # 叠到评测镜像里的位置


TREES = (
    Tree("skills", "opt/agent/config/opencode/skills", "skills",
         ("/opt/agent/config/opencode/skills", "/data/config/opencode/skills")),
    Tree("AGENTS.md", "opt/agent/config/opencode/AGENTS.md", "AGENTS.md",
         ("/opt/agent/config/opencode/AGENTS.md", "/data/config/opencode/AGENTS.md")),
    Tree("plugins", "opt/agent/opencode-plugins", "opencode-plugins", ("/opt/agent/opencode-plugins",)),
)

# git 路径 → (树, 树内路径)。不在这里的改动不进被测镜像,按 NOT_IN_IMAGE 归类说明
GIT_MAP = (
    ("agent/common/", "skills", "common/"),
    ("agent/scripts/registry/", "skills", "scripts/registry/"),
    ("agent/skills/", "skills", ""),
    ("docker/opencode-plugins/", "plugins", ""),
)
NOT_IN_IMAGE = (
    ("agent/tests/", "单测"),
    ("docker/tests/", "单测"),
    ("agent/grmp_middleware/", "中间件 mock(进 grmp 镜像,不进被测镜像)"),
    ("agent/tools/", "仓库工具(不进镜像)"),
    ("agent/UPSTREAM", "上游记录(不进镜像)"),
    ("agent/skills/gaussdb-kb-import/", "知识库导入技能(运行时镜像不带)"),
    ("agent/skills/gaussdb-kb-init/", "知识库导入技能(运行时镜像不带)"),
    ("agent/AGENTS-kb-import.md", "导入环境的 AGENTS.md(运行时镜像不带)"),
)


@dataclass(frozen=True)
class Change:
    status: str      # A 新增 / M 修改 / D 删除
    tree: str
    rel: str         # 树内路径;单文件树为 ""

    @property
    def key(self) -> str:
        return "%s:%s" % (self.tree, self.rel) if self.rel else self.tree


def _ignored(rel: Path) -> bool:
    return any(part in IGNORED_NAMES for part in rel.parts) or rel.suffix in IGNORED_SUFFIXES


def _files(root: Path, tree: str) -> set[str]:
    if not root.is_dir():
        return set()
    out = set()
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if p.is_file() and not _ignored(rel):
            if tree == "skills" and rel.parts[0] in RUNTIME_EXCLUDED_SKILLS:
                continue
            out.add(rel.as_posix())
    return out


def _same(a: Path, b: Path) -> bool:
    """按字节比较(标准库 filecmp 按大小 + 修改时间缓存结果,同大小、同一时刻写的两份会误判成相同)。"""
    return a.read_bytes() == b.read_bytes()


def tree_changes(tree: Tree, base_root: Path, ws_root: Path) -> list[Change]:
    """一棵树的差异(按内容比较)。单文件树(AGENTS.md)rel 为空。"""
    base, ws = base_root / tree.base, ws_root / tree.ws
    if base.is_file() or ws.is_file():
        if not ws.is_file():
            return [Change("D", tree.name, "")] if base.is_file() else []
        if not base.is_file():
            return [Change("A", tree.name, "")]
        return [] if _same(base, ws) else [Change("M", tree.name, "")]
    old, new = _files(base, tree.name), _files(ws, tree.name)
    out = [Change("A", tree.name, r) for r in sorted(new - old)]
    out += [Change("D", tree.name, r) for r in sorted(old - new)]
    out += [Change("M", tree.name, r) for r in sorted(old & new) if not _same(base / r, ws / r)]
    return sorted(out, key=lambda c: c.key)


def git_key(path: str) -> str | None:
    """git 路径 → 叠加清单里的键(树:树内路径);不进被测镜像返回 None。"""
    if path == "agent/AGENTS.md":
        return "AGENTS.md"
    for prefix, tree, inner in GIT_MAP:
        if path.startswith(prefix):
            rel = inner + path[len(prefix):]
            if tree == "skills" and prefix == "agent/skills/" and rel.split("/", 1)[0] in RUNTIME_EXCLUDED_SKILLS:
                return None
            return "%s:%s" % (tree, rel)
    return None


def not_in_image_reason(path: str) -> str:
    return next((why for prefix, why in NOT_IN_IMAGE if path.startswith(prefix)), "其他(请人工确认是否影响诊断)")


def cross_check(changes: list[Change], git_paths: list[str]) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """(镜像差异里有、git 里没有的键, git 里改了、属于诊断链路却与镜像相同的路径, 不进镜像的 git 改动按原因分组)。"""
    keys = {c.key for c in changes}
    mapped = {p: git_key(p) for p in git_paths}
    from_git = {k for k in mapped.values() if k}
    unexplained = sorted(keys - from_git)
    same = sorted(p for p, k in mapped.items() if k and k not in keys and not _ignored(Path(p)))
    skipped: dict[str, list[str]] = {}
    for p, k in sorted(mapped.items()):
        if k is None and not _ignored(Path(p)):
            skipped.setdefault(not_in_image_reason(p), []).append(p)
    return unexplained, same, skipped


def targets_of(change: Change) -> list[str]:
    tree = next(t for t in TREES if t.name == change.tree)
    return [t + ("/" + change.rel if change.rel else "") for t in tree.targets]


def stage(changes: list[Change], ws_root: Path, out: Path) -> list[str]:
    """把新增 / 修改的文件按镜像路径摆进 out/rootfs/(0644,原本可执行的 0755);返回要删除的镜像路径。"""
    rootfs, deleted = out / "rootfs", []
    for top in ("opt/eval", "data"):         # Dockerfile.ws161 的两条 COPY 都要有源目录
        (rootfs / top).mkdir(parents=True, exist_ok=True)
    for c in changes:
        if c.status == "D":
            deleted += targets_of(c)
            continue
        tree = next(t for t in TREES if t.name == c.tree)
        src = ws_root / tree.ws / c.rel if c.rel else ws_root / tree.ws
        mode = 0o755 if src.stat().st_mode & 0o111 else 0o644
        for target in targets_of(c):
            dst = rootfs / target.lstrip("/")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(mode)
    for d in [rootfs, *rootfs.rglob("*")]:   # COPY 会把已有目录的权限改成源目录的:统一 0755,与镜像里一致
        if d.is_dir():
            d.chmod(0o755)
    return deleted


def overlay_text(changes: list[Change], meta: dict[str, str], cross: tuple) -> str:
    unexplained, same, skipped = cross
    counts = {s: sum(1 for c in changes if c.status == s) for s in "AMD"}
    lines = ["# 评测用叠加镜像:只用于 Harbor 评测,不是发布物(由 eval/harbor/env/build.sh runtime-ws 生成)", "",
             "标签:%s" % meta["tag"],
             "基于:%s(产品镜像 %s + 评测外壳 env/Dockerfile)" % (meta["base_image"], meta["product_image"]),
             "构建:%s" % meta["built_at"],
             "工作区:%s" % meta["git"],
             "比对:产品镜像里的实际文件与工作区 install-opencode.sh 的安装产物逐一按内容比较;"
             "与 git diff %s..工作区 互相核对" % meta["since"], "",
             "叠加 %d 个文件(新增 %d、修改 %d、删除 %d):" % (len(changes), counts["A"], counts["M"], counts["D"])]
    lines += ["  %s %s → %s" % (c.status, c.key, "、".join(targets_of(c))) for c in changes]
    lines += ["", "工作区相对 %s 有改动、但不进被测镜像(没有叠):" % meta["since"]]
    lines += ["  %s:%d 个,如 %s" % (why, len(ps), "、".join(ps[:3])) for why, ps in skipped.items()] or ["  无"]
    if same:
        lines += ["", "git 里有改动、内容却与镜像相同(没有叠):"] + ["  " + p for p in same]
    if unexplained:
        lines += ["", "镜像实测差异里有、git 里没有(镜像不是从 %s 建的?):" % meta["since"]] + ["  " + k for k in unexplained]
    return "\n".join(lines) + "\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def git_state(repo: Path, since: str) -> tuple[str, list[str]]:
    """(工作区状态摘要, 相对 since 改动过的路径:已跟踪的差异 + 未跟踪的文件)。"""
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    head = _git(repo, "rev-parse", "--short", "HEAD").strip()
    ahead = _git(repo, "rev-list", "--count", "%s..HEAD" % since).strip()
    status = [ln for ln in _git(repo, "status", "--porcelain", "--", "agent", "docker").splitlines() if ln]
    untracked = [ln[3:] for ln in status if ln.startswith("??")]
    tracked = _git(repo, "diff", "--name-only", since, "--", "agent", "docker").split()
    others = _git(repo, "ls-files", "--others", "--exclude-standard", "--", "agent", "docker").split()
    summary = "分支 %s,HEAD %s(%s 之后 %s 个提交);agent/、docker/ 未提交:已改 %d 处、未跟踪 %d 处" % (
        branch, head, since, ahead, len(status) - len(untracked), len(untracked))
    return summary, sorted(set(tracked) | set(others))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("base", "ws", "out", "repo"):
        ap.add_argument("--" + name, required=True, type=Path)
    ap.add_argument("--since", default="4450252", help="比对基准提交(产品镜像对应的版本,默认 v1.6.0 = 4450252)")
    for name in ("product-image", "base-image", "tag"):
        ap.add_argument("--" + name, required=True)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    changes = [c for t in TREES for c in tree_changes(t, args.base, args.ws)]
    if not changes:
        print("工作区与产品镜像没有差异,不用叠", file=sys.stderr)
        return 1
    summary, git_paths = git_state(args.repo, args.since)
    cross = cross_check(changes, git_paths)
    if cross[0]:
        print("镜像实测差异里有、git diff %s 里没有:%s(产品镜像不是从 %s 建的?)" % (
            args.since, "、".join(cross[0][:5]), args.since), file=sys.stderr)
        return 1
    deleted = stage(changes, args.ws, args.out)
    meta = {"tag": args.tag, "base_image": args.base_image, "product_image": args.product_image, "since": args.since,
            "built_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "git": summary}
    evaldir = args.out / "rootfs" / "opt" / "eval"
    evaldir.mkdir(parents=True, exist_ok=True)
    (evaldir / "OVERLAY.txt").write_text(overlay_text(changes, meta, cross), encoding="utf-8")
    (evaldir / "overlay-deleted.txt").write_text("".join(p + "\n" for p in deleted), encoding="utf-8")
    for why, paths in cross[2].items():
        if why.startswith("其他"):
            print("提醒:工作区有改动但没叠(%s):%s" % (why, "、".join(paths)), file=sys.stderr)
    print("叠加 %d 个文件(%s),上下文 %s" % (len(changes), summary, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
