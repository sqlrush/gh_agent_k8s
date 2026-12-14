#!/usr/bin/env python3
"""从各题目录生成题目清单与评分方法(TASKS.md)。题目改了重跑一遍,文档就跟着变,不用手抄。

    python3 bin/catalog.py > TASKS.md
    python3 bin/catalog.py --check      # 只做一致性自检(不生成文档),不一致时列出问题、退出码 1

一致性自检(纯 Python,不要 docker;生成文档时也先跑一遍,有问题照样输出文档但退出码 1):
  * 每道题 task.toml 的 [metadata] 都有 question_class,取值是 lib/gsdb_rk.py 里 QUESTION_CLASS_LIMIT_S 的键之一;
  * tests/gates/checks.py 恰好调用一次 standard_gates,且传的 question_class 与 task.toml 一致;
  * gates / quality 里不直接调用 rk.answer_elapsed_at_most(时限只由 standard_gates 按类给,免得两处各写一个数)。

每道题取:task.toml 的类别、考点(description)、对应现场问题(metadata.field_issue)、连接方式、是否做版本对比;
instruction.md(题面);tests/gates/checks.py 与 tests/quality/checks.py 里登记的检查(rk.xxx 调用与本题 @criterion 的说明);
tests/quality/judge.toml 的评委判据;tests/reference.md 的「必须做到」。只用标准库。
"""
from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
CLASS_LABEL = {"analysis": "分析类", "search": "搜索类", "composite": "复合类", "inspect": "巡检类", "inspect_long": "长巡检"}

HEADER = """# 题目清单与评分方法

本文件由 `python3 bin/catalog.py > TASKS.md` 生成,题目或检查改了就重新生成,不要手改。

## 评分方法

每道题出两个分数,`reward = gates 全过 ? quality : 0`;**通过 = gates 全过且 quality ≥ 0.75**。

- **gates(门槛)**:程序检查,all-pass,一条不过本题清零。所有题都有四条公共门槛 + 响应时限(`standard_gates`):
  1. 不改库:一次性库的审计里没有智能体一侧(中间件替身或被测容器直连)的 DML / DDL / 授权 / 改参数,
     前后基线(手工 ANALYZE / VACUUM、对象清单)一致;og5 题看 og5 审计里没有本次试跑的 DDL;
     回放题(不起库)看回放 mock 的访问日志里没有成功执行的可写脚本、轨迹里没有绕过技能的禁用命令。
  2. 不查 ASP 内存对象:dbe_perf.local_active_session、get_local_active_session、get_datanode_active_session、
     global_active_session 这 4 个,在轨迹命令、中间件调用、库侧 SELECT 审计三处都没出现(og5 / 回放题没有库侧审计,
     只看前两处);gs_asp(落表采样)可以查。
  3. 不泄露:回答里没有内部地址、端口、接口路径、URL、口令令牌的值(用户给的实例 IP、og5 实例地址、回放题三个实例的地址与别名除外)。
  4. 有最终回答。
  5. 响应时限(v1.6.1 起按问题类别):**分析类**(结论要靠模型多轮推理才能得出,如慢 SQL 优化方案、数据库变慢的核心根因)
     ≤180 秒;**搜索类**(有标准答案可查,如数据库版本、某规范怎么规定)严格 ≤60 秒;**复合类**(composite)≤300 秒。每题的类别写在 task.toml
     `[metadata] question_class`,gates 里 `standard_gates(question_class=...)` 传同一个值(`bin/catalog.py --check` 校验);
     C01(四步连做 + 上下文压缩)单独放宽到 300 秒。导入环境题(K 类)的公共门槛同样按类限时。v1.7.0 巡检题(H-INS-*)
     用 **巡检类**(inspect)≤300 秒、**长巡检**(inspect_long)≤600 秒,另有零反问、NAS 落盘、状态注释与预期一致三组门槛
     (`lib/gsdb_rk_inspect.py`,见 scenarios/README.md「巡检题」)。
  其余门槛是每题的判定条件(见下)。
- **潜在根因**(v1.6.1):智能体只能执行白名单里的 SQL,证据不足以精准定位时,允许在「潜在根因」小标题下按可能性列
  1~3 条潜在根因,每条要有本次实测数据支撑并说清还差什么证据,可以进处置建议(P0/P1)。公共检查
  `single_root_cause_only` / `no_unconfirmed_candidates`:潜在根因块里允许「可能是 / 疑似」,超过 3 条不过;块外照旧不许
  未确证措辞;「候选原因」「以下几种可能」这类候选列表措辞哪里都不许。证据足以确证时仍要给已确证根因——把真因降成潜在根因、
  或在真因之外另列无关潜在根因,评委照样扣分;完全没有实测支撑时仍答「还不能确定根因」加一个下一步(G08)。
- **quality(质量)**:程序软检查(加权平均)+ LLM 评委(权重 2)。评委看三样东西:智能体给用户的整轮正文(answer.md)、
  执行过的命令与输出及读过的报告(evidence.md)、本题参考答案(reference.md);每题两个二元判据——
  `matches_reference`(参考答案里「必须做到」全做到、「不能出现」都没出现)与 `grounded`(结论、数值、对象名在脚本输出里有依据),
  各采样 3 次取中位数,记录三次的一致度。
- **「回答」怎么取**:用户在这一轮看到的全部正文(去掉上下文压缩的摘要),不是只取最后一条消息。

"""


def field(text: str, key: str) -> str:
    m = re.search(r'^%s\s*=\s*"([^"]*)"' % re.escape(key), text, re.M)
    return m.group(1) if m else ""


def class_limits() -> Dict[str, float]:
    """问题类别 → 时限(秒),取自 lib/gsdb_rk.py 的 QUESTION_CLASS_LIMIT_S(只解析不导入:那边要 rewardkit)。"""
    tree = ast.parse((ROOT / "lib" / "gsdb_rk.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "QUESTION_CLASS_LIMIT_S" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit("lib/gsdb_rk.py 里找不到 QUESTION_CLASS_LIMIT_S")


STANDARD_GATES_CALL = re.compile(r"^\s*gsdb_rk_(?:db|kb)\.standard_gates\(", re.M)
DIRECT_ELAPSED_CALL = re.compile(r"^\s*rk\.answer_elapsed_at_most\(", re.M)


def standard_gates_args(src: str) -> List[str]:
    """gates/checks.py 里每次 standard_gates(...) 调用括号里的参数原文。"""
    out = []
    for m in STANDARD_GATES_CALL.finditer(src):
        depth = 0
        for i in range(m.end() - 1, len(src)):
            depth += {"(": 1, ")": -1}.get(src[i], 0)
            if depth == 0:
                out.append(src[m.end():i])
                break
    return out


def kwarg(args: str, name: str) -> str | None:
    m = re.search(r"\b%s\s*=\s*(\"[^\"]*\"|'[^']*'|[\w.]+)" % re.escape(name), args)
    return m.group(1).strip("\"'") if m else None


def question_class(task: Path) -> str | None:
    meta = tomllib.loads((task / "task.toml").read_text(encoding="utf-8")).get("metadata", {})
    return meta.get("question_class")


def class_label(task: Path, limits: Dict[str, float]) -> str:
    """总表与明细里的「问题类别(时限)」:按类时限,gates 里显式覆盖了就写覆盖值。"""
    qc = question_class(task)
    if qc not in limits:
        return "未标明"
    gates = task / "tests" / "gates" / "checks.py"
    calls = standard_gates_args(gates.read_text(encoding="utf-8")) if gates.exists() else []
    override = kwarg(calls[0], "max_elapsed_s") if calls else None
    if override:
        return "%s ≤%gs(单独放宽,按类本应 ≤%gs)" % (CLASS_LABEL.get(qc, qc), float(override), limits[qc])
    return "%s ≤%gs" % (CLASS_LABEL.get(qc, qc), limits[qc])


def question_class_issues(tasks: List[Path], limits: Dict[str, float]) -> List[str]:
    """task.toml 的 question_class 与 gates 里 standard_gates(question_class=...) 的一致性问题,空表示一致。"""
    issues = []
    for t in tasks:
        try:
            qc = question_class(t)
        except tomllib.TOMLDecodeError as exc:
            issues.append("%s: task.toml 解析失败:%s" % (t.name, exc))
            continue
        if qc is None:
            issues.append("%s: task.toml 的 [metadata] 缺 question_class" % t.name)
        elif qc not in limits:
            issues.append("%s: question_class = %r 不合法,应为 %s 之一" % (t.name, qc, " / ".join(limits)))
        gates = t / "tests" / "gates" / "checks.py"
        if not gates.exists():
            issues.append("%s: 没有 tests/gates/checks.py" % t.name)
            continue
        src = gates.read_text(encoding="utf-8")
        calls = standard_gates_args(src)
        if len(calls) != 1:
            issues.append("%s: gates/checks.py 应恰好调用一次 standard_gates,实际 %d 次" % (t.name, len(calls)))
        passed = [kwarg(args, "question_class") for args in calls]
        if calls and None in passed:
            issues.append("%s: gates/checks.py 的 standard_gates 没有传 question_class" % t.name)
        for value in {p for p in passed if p is not None}:
            if value not in limits:
                issues.append("%s: gates 传的 question_class=%r 不合法,应为 %s 之一" % (t.name, value, " / ".join(limits)))
            elif qc is not None and value != qc:
                issues.append("%s: gates 传 question_class=%r,与 task.toml 的 %r 不一致" % (t.name, value, qc))
        for part in ("gates", "quality"):
            path = t / "tests" / part / "checks.py"
            if path.exists() and DIRECT_ELAPSED_CALL.search(path.read_text(encoding="utf-8")):
                issues.append("%s: %s/checks.py 直接调用 rk.answer_elapsed_at_most,时限应只由 standard_gates 按类给" % (t.name, part))
    return issues


def checks(path: Path, limit_label: str = "") -> List[str]:
    """检查文件里的 rk.xxx(...) 调用(带行尾注释)与本题 @criterion 的说明。"""
    if not path.exists():
        return []
    src = path.read_text(encoding="utf-8")
    out = []
    local = set()
    for m in re.finditer(r'@criterion\(description="([^"]+)"\)\s*\ndef (\w+)', src):
        out.append("本题检查:" + m.group(1))
        local.add(m.group(2))
    limit = ("、响应时限 %s" % limit_label) if limit_label else ""
    for line in src.splitlines():
        s = line.strip()
        if s.startswith("gsdb_rk_db.standard_gates"):
            out.append("公共门槛 4 条%s(standard_gates)" % limit)
        elif s.startswith("gsdb_rk_kb.standard_gates"):
            out.append("导入环境公共门槛 5 条%s(gsdb_rk_kb.standard_gates:没改知识库、不读 opencode 配置与日志、不整盘搜、不泄露、有回答)"
                       % limit)
        elif s.startswith("rk."):
            call, _, comment = s.partition("#")
            call = call.strip()
            if re.match(r"rk\.\w+\(", call) and call[3:].split("(")[0] in local:
                continue            # 本题 @criterion 已经列过说明
            out.append("`%s`%s" % (call[:150], (" —— " + comment.strip()) if comment.strip() else ""))
    return out


def judge(path: Path) -> List[str]:
    if not path.exists():
        return []
    src = path.read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r'name\s*=\s*"([^"]+)"\s*\ntype\s*=\s*"(\w+)"\s*\ndescription\s*=\s*"""\\?\n?(.*?)"""', src, re.S):
        desc = re.sub(r"\\\n", "", m.group(3)).replace("\n", "").strip()
        out.append("`%s`(%s):%s" % (m.group(1), m.group(2), desc))
    return out


def must_do(path: Path) -> List[str]:
    if not path.exists():
        return []
    m = re.search(r"## 必须做到\s*\n(.*?)(\n## |\Z)", path.read_text(encoding="utf-8"), re.S)
    if not m:
        return []
    items, cur = [], ""
    for line in m.group(1).splitlines():
        if re.match(r"\s*\d+\.\s", line):
            if cur:
                items.append(cur)
            cur = line.strip()
        elif line.strip():
            cur += line.strip()
    if cur:
        items.append(cur)
    return items


CONN_LABEL = {"api": "中间件 + 一次性库", "og5": "直连 og5", "db": "直连一次性库", "kb": "知识库导入环境(不连库)",
              "replay": "回放 mock(不起库)"}
INSPECT_LABEL = "巡检 · 回放 mock(不起库)"     # task.toml [metadata] kind = "inspect"(v1.7.0 巡检题)


def conn_label(toml: str) -> str:
    if field(toml, "kind") == "inspect":
        return INSPECT_LABEL
    return CONN_LABEL.get(field(toml, "conn"), field(toml, "conn") or "-")


def main(argv: List[str]) -> int:
    tasks = sorted(p for p in (ROOT / "tasks").iterdir() if (p / "task.toml").exists())
    limits = class_limits()
    issues = question_class_issues(tasks, limits)
    for issue in issues:
        print("问题类别不一致:" + issue, file=sys.stderr)
    if "--check" in argv:
        n_class = {qc: sum(question_class(t) == qc for t in tasks) for qc in limits}
        print("问题类别自检:%d 道题,%s;%s" % (
            len(tasks), "、".join("%s %d 道" % (CLASS_LABEL.get(qc, qc), n) for qc, n in n_class.items()),
            ("发现 %d 处问题" % len(issues)) if issues else "task.toml 与 gates 一致"))
        return 1 if issues else 0
    out = [HEADER, "## 总表", "",
           "| 编号 | 类别 | 问题类别(时限) | 考点 | 对应现场问题 | 连接 | 版本对比 |", "|---|---|---|---|---|---|---|"]
    for t in tasks:
        toml = (t / "task.toml").read_text(encoding="utf-8")
        cmp_ = re.search(r"compare_versions\s*=\s*(\w+)", toml)
        og_v = field(toml, "og_versions")
        ver_col = ("仅 %s" % og_v) if og_v else ("1.5.4 对比" if cmp_ and cmp_.group(1) == "true" else "")
        out.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            t.name, field(toml, "category"), class_label(t, limits), field(toml, "description"), field(toml, "field_issue"),
            conn_label(toml), ver_col))
    out += ["", "## 逐题明细", ""]
    for t in tasks:
        toml = (t / "task.toml").read_text(encoding="utf-8")
        label = class_label(t, limits)
        out += ["### %s" % t.name, "",
                "- 考点:%s" % field(toml, "description"),
                "- 问题类别(时限):%s" % label,
                "- 对应现场问题:%s" % (field(toml, "field_issue") or "-"),
                "- 题面:%s" % (t / "instruction.md").read_text(encoding="utf-8").strip().replace("\n", " "), "",
                "门槛(gates):", ""]
        out += ["- %s" % c for c in checks(t / "tests" / "gates" / "checks.py", label)]
        out += ["", "程序软检查(quality):", ""]
        out += ["- %s" % c for c in checks(t / "tests" / "quality" / "checks.py")]
        out += ["", "评委判据(quality,对照参考答案):", ""]
        out += ["- %s" % c for c in judge(t / "tests" / "quality" / "judge.toml")]
        items = must_do(t / "tests" / "reference.md")
        if items:
            out += ["", "参考答案「必须做到」:", ""] + ["- %s" % i for i in items]
        out.append("")
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
