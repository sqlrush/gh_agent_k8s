"""GRMP 回放 mock 交付镜像的构建上下文:从仓库挑出回放引擎、正式回放题的场景剧本(去注释)与题面。

    python3 -I pack.py --src <仓库根> --out <上下文目录> --version agent-v1.7.0-r1 [--no-api]

产出 <out>/opt/(Dockerfile 原样拷到镜像的 /opt/grmp-replay/):
  engine/grmp_middleware/   回放 mock:grmp_mock 的全部 .py 与列结构基线 JSON、白名单导入工具;
                            不带基线录制工具(baseline/*.py、run.sh、setup.sql)与说明文档
  engine/common/            mock 用到的公共模块:静态 import 闭包 + common/grmp、common/backends 两个包
  scenes/_base/*.yaml       统一环境
  scenes/<题号>/world.yaml  本题剧本
  scenes/<题号>/question.md 题面(巡检题是触发报文模板 trigger.json;L0 变体与原题共用一个场景)
  entry.py VERSION
另产出 <out>/wl/(只在构建的白名单阶段用,不进最终镜像):交付的全量白名单 DML docs/delivery/scripts.sql、
管控 API 登记 DML docs/delivery/scripts-api.sql(v1.7.0;Dockerfile 先 SQL 后 API 导入)与导入工具 wl_import.py。
scripts-api.sql 缺了就失败 —— 少了它回放 mock 一条管控 API 都没有,巡检的平台侧全成「未登记」;
1.7.0 以前的检出(本来就没有 API 登记)加 --no-api。
剧本去掉全部注释(注释里写着故障原委,等于参考答案),逐个文件核对去注释前后 YAML 解析结果相同,不同就失败。
不拷参考答案、门槛、标准解(reference.md、gates.yaml、oracle/)。题号取 eval/harbor/tasks/H-*(正式回放题)。
产品镜像的 registry(一致性检查与只读标记用)由 build.sh 拷进 engine/scripts/registry,不在这里。
拷出来的东西里出现开发路径、内部代号就失败(FORBIDDEN);可疑字样(SUSPICIOUS)只列出来,人看。
"""
from __future__ import annotations

import argparse
import hashlib
import modulefinder
import pathlib
import re
import shutil
import sys
from typing import Iterable, List, Optional, Sequence, Tuple

import yaml

ENGINE_ENTRIES = (
    "grmp_middleware/grmp_mock/__main__.py",
    "grmp_middleware/grmp_mock/replay/check.py",
    "grmp_middleware/grmp_mock/replay/run.py",
    "grmp_middleware/grmp_register.py",
)
COMMON_PACKAGES = ("common/grmp", "common/backends")
FORBIDDEN = re.compile(r"/Users/|sqlrush|gh_agent|eval/harbor|/tmp/ovl|/workspace/sqlrush")
SUSPICIOUS = re.compile(r"harbor|oracle|reference\.md|gates\.yaml|参考答案|标准解|门槛|判分|评委|\bws\d\b", re.I)
DELIVERY_DML = "docs/delivery/scripts.sql"
DELIVERY_API_DML = "docs/delivery/scripts-api.sql"
# 评测侧的标注(冒烟核对首诊评估时段用,bin/smoke_window.py),mock 不读;交付镜像里去掉
EVAL_ONLY_KEYS = ("fault_window",)
TEMPLATE = re.compile(r"\{\{(.*?)\}\}")
BLOCK_START = re.compile(r"[|>][-+0-9]*$")
QUOTE_OPENERS = set(":[{,-")


class PackError(RuntimeError):
    """上下文准备失败(剧本去注释后对不上、出现开发路径等)。"""


# -- YAML 去注释 --------------------------------------------------------------------------------

def _comment_at(line: str) -> Optional[int]:
    """行内注释开始的位置(不在引号里、在行首或空白之后的 #);没有返回 None。"""
    quote, prev, i = None, "", 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"" and (not prev.strip() or prev.strip()[-1] in QUOTE_OPENERS):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return i
        prev += ch
        i += 1
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def strip_comments(text: str) -> str:
    """去掉 YAML 注释:整行注释删掉,行尾注释截掉;块标量(| 或 >)里的内容原样保留。"""
    out: List[str] = []
    block_indent: Optional[int] = None
    for line in text.splitlines():
        if block_indent is not None and (not line.strip() or _indent(line) > block_indent):
            out.append(line)
            continue
        block_indent = None
        pos = _comment_at(line)
        kept = (line if pos is None else line[:pos]).rstrip()
        if not kept.strip():
            if pos is None:
                out.append("")
            continue
        out.append(kept)
        if BLOCK_START.search(kept):
            block_indent = _indent(kept)
    return "\n".join(out).strip("\n") + "\n"


def _parse_for_compare(text: str, where: str):
    neutral = TEMPLATE.sub(lambda m: "TPL_" + m.group(1).strip().encode("utf-8").hex(), text)
    try:
        return yaml.safe_load(neutral)
    except yaml.YAMLError as exc:
        raise PackError("%s 解析失败:%s" % (where, exc)) from exc


def drop_top_keys(text: str, keys: Sequence[str]) -> str:
    """去掉顶层的这几个键(连同缩进的续行);去注释之后调用,文本里已没有注释行。"""
    out, skipping = [], False
    for line in text.splitlines():
        top = line[:1] not in ("", " ", "\t")
        if top:
            skipping = line.split(":", 1)[0].strip() in keys
        if not skipping:
            out.append(line)
    return "\n".join(out).strip("\n") + "\n"


def _without(data, keys: Sequence[str]):
    return {k: v for k, v in data.items() if k not in keys} if isinstance(data, dict) else data


def stripped_yaml(path: pathlib.Path) -> str:
    """去注释、去掉评测侧标注键后的剧本文本;与原文(去掉那几个键)解析结果不同就抛 PackError。"""
    text = path.read_text(encoding="utf-8")
    clean = drop_top_keys(strip_comments(text), EVAL_ONLY_KEYS)
    want = _without(_parse_for_compare(text, str(path)), EVAL_ONLY_KEYS)
    if want != _parse_for_compare(clean, str(path) + "(去注释后)"):
        raise PackError("%s 去注释后解析结果变了(块标量或引号里的 # 没认对)" % path)
    return clean


# -- 拷贝 ---------------------------------------------------------------------------------------

_SCENARIO_LINE = re.compile(r'^scenario\s*=\s*"([^"]+)"', re.M)


def _scenario_of(task_dir: pathlib.Path) -> str:
    """题目对应的场景:task.toml 的 scenario(L0 变体 H-INS-03-L0 与原题共用 INS-03 的世界);没写按目录名去掉 H-。"""
    toml = task_dir / "task.toml"
    found = _SCENARIO_LINE.search(toml.read_text(encoding="utf-8")) if toml.is_file() else None
    return found.group(1) if found else task_dir.name[2:]


def task_ids(src: pathlib.Path) -> List[str]:
    tasks = src / "eval" / "harbor" / "tasks"
    ids = sorted({_scenario_of(p) for p in tasks.glob("H-*") if p.is_dir()})
    if not ids:
        raise PackError("%s 下没有回放题(H-*)" % tasks)
    return ids


# 巡检题的题面是调度方发来的触发报文模板:{{T-10m}} / {{D0}} 这类占位符在发题时按回放锚点渲染成绝对时刻
TRIGGER_HEAD = "巡检触发报文(时刻是占位符,发题时按回放锚点渲染):\n\n"


def _write(dst: pathlib.Path, text: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(text, encoding="utf-8")


def pack_scenes(src: pathlib.Path, out: pathlib.Path, ids: Sequence[str]) -> List[str]:
    scen = src / "eval" / "harbor" / "scenarios"
    base_files = sorted((scen / "_base").glob("*.yaml"))
    for path in base_files:
        _write(out / "scenes" / "_base" / path.name, stripped_yaml(path))
    for tid in ids:
        world = scen / tid / "world.yaml"
        if not world.is_file():
            raise PackError("场景 %s 缺 world.yaml" % tid)
        _write(out / "scenes" / tid / "world.yaml", stripped_yaml(world))
        _write(out / "scenes" / tid / "question.md", _question_text(scen / tid))
    return [p.name for p in base_files]


def _question_text(scene: pathlib.Path) -> str:
    """题面:诊断题取 instruction.md;巡检题(v1.7.0)没有它,取触发报文模板 trigger.json(时刻是占位符)。"""
    question, trigger = scene / "instruction.md", scene / "trigger.json"
    if question.is_file():
        return question.read_text(encoding="utf-8").strip() + "\n"
    if trigger.is_file():
        return TRIGGER_HEAD + trigger.read_text(encoding="utf-8").strip() + "\n"
    raise PackError("场景 %s 缺题面:instruction.md 或 trigger.json 至少要有一个" % scene.name)


def _engine_files(agent: pathlib.Path) -> Iterable[pathlib.Path]:
    mock = agent / "grmp_middleware" / "grmp_mock"
    for path in sorted(mock.rglob("*.py")):
        if "baseline" not in path.relative_to(mock).parts:
            yield path
    yield from sorted((mock / "replay" / "baseline").glob("*.json"))
    yield agent / "grmp_middleware" / "__init__.py"
    yield agent / "grmp_middleware" / "grmp_register.py"


def _common_files(agent: pathlib.Path) -> List[pathlib.Path]:
    finder = modulefinder.ModuleFinder(path=[str(agent)] + sys.path)
    for entry in ENGINE_ENTRIES:
        finder.run_script(str(agent / entry))
    common = agent / "common"
    found = {pathlib.Path(m.__file__).resolve() for m in finder.modules.values() if m.__file__}
    files = {p for p in found if common.resolve() in p.parents}
    for pkg in COMMON_PACKAGES:
        files.update(p.resolve() for p in (agent / pkg).glob("*.py"))
    return sorted(files)


def pack_engine(src: pathlib.Path, out: pathlib.Path) -> Tuple[int, int]:
    agent = (src / "agent").resolve()
    engine = list(_engine_files(agent))
    common = _common_files(agent)
    for path in engine + common:
        dst = out / "engine" / path.resolve().relative_to(agent)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
    return len(engine), len(common)


# -- 检查 ---------------------------------------------------------------------------------------

def pack_whitelist(src: pathlib.Path, wl_dir: pathlib.Path, here: pathlib.Path, with_api: bool = True) -> List[str]:
    """交付白名单 DML(with_api 时连同管控 API 登记 DML)与导入工具放进 <ctx>/wl/;返回各 DML 的 sha256 前 16 位。"""
    wanted = [(DELIVERY_DML, "scripts.sql")] + ([(DELIVERY_API_DML, "scripts-api.sql")] if with_api else [])
    missing = [rel for rel, _ in wanted if not (src / rel).is_file()]
    if missing:
        hint = "(1.7.0 以前的检出没有管控 API 登记,加 --no-api)" if DELIVERY_API_DML in missing else ""
        raise PackError("没有交付白名单 %s%s" % ("、".join(missing), hint))
    wl_dir.mkdir(parents=True, exist_ok=True)
    for rel, name in wanted:
        shutil.copy2(src / rel, wl_dir / name)
    shutil.copy2(here / "wl_import.py", wl_dir / "wl_import.py")
    return [hashlib.sha256((src / rel).read_bytes()).hexdigest()[:16] for rel, _ in wanted]


def scan(root: pathlib.Path) -> Tuple[List[str], List[str]]:
    """返回 (开发路径 / 内部代号命中, 可疑字样命中),各为「文件:行号: 内容」。"""
    bad, odd = [], []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for no, line in enumerate(lines, 1):
            where = "%s:%d: %s" % (path.relative_to(root), no, line.strip()[:120])
            if FORBIDDEN.search(line):
                bad.append(where)
            elif SUSPICIOUS.search(line):
                odd.append(where)
    return bad, odd


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="准备 GRMP 回放 mock 交付镜像的构建上下文")
    ap.add_argument("--src", required=True, help="仓库根")
    ap.add_argument("--out", required=True, help="上下文目录(写到 <out>/opt/)")
    ap.add_argument("--version", required=True, help="镜像版本,写进 VERSION")
    ap.add_argument("--no-api", action="store_true",
                    help="不带管控 API 登记 DML(1.7.0 以前的检出);默认带,缺了就失败")
    args = ap.parse_args(argv)
    src, out = pathlib.Path(args.src), pathlib.Path(args.out) / "opt"
    here = pathlib.Path(__file__).resolve().parent
    try:
        ids = task_ids(src)
        base = pack_scenes(src, out, ids)
        n_engine, n_common = pack_engine(src, out)
        dml_sha = pack_whitelist(src, pathlib.Path(args.out) / "wl", here, with_api=not args.no_api)
        shutil.copy2(here / "entry.py", out / "entry.py")
        _write(out / "VERSION", args.version + "\n")
        bad, odd = scan(out)
    except PackError as exc:
        print("pack: %s" % exc, file=sys.stderr)
        return 1
    print("pack: 题目 %d 道(%s);统一环境 %s;引擎文件 %d 个,公共模块 %d 个;白名单 DML sha256 %s%s"
          % (len(ids), " ".join(ids), " ".join(base), n_engine, n_common, " / ".join(dml_sha),
             "(不含管控 API 登记)" if args.no_api else "(scripts.sql / scripts-api.sql)"))
    for line in odd:
        print("pack: 可疑字样(人看) %s" % line)
    if bad:
        print("pack: 有开发路径或内部代号,不构建:\n  " + "\n  ".join(bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
