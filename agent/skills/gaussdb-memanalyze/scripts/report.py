"""Report rendering (pure — no DB, no judgement).

The capability probe goes first, on purpose: before reading a single number the
user must know which layers had data and which were blind, and why.

唯一读外部的是 markdown 里的「本行知识库参照」小节(读知识库文件 / 索引,不连业务库;
失败只降级成「未接入」,见 common/kbsection.py)。
"""
from __future__ import annotations

import json

import render
from common import kbsection, limits
from model import (
    DIM_CONFIG, DIM_CONTEXT, DIM_INSTANCE, DIM_OPERATOR, DIM_SESSION, DIM_SQL,
    MemEvidence, Severity,
)

_LAYER_ROWS = (
    ("L1 实例级", DIM_INSTANCE, "instance", None),
    ("L2 上下文", DIM_CONTEXT, "session_ctx", "L2"),
    ("L3 会话级", DIM_SESSION, "session_mem", None),
    ("L4 SQL 级", DIM_SQL, "wlm_session", "L4"),
    ("L5 算子级", DIM_OPERATOR, "wlm_operator", "L5"),
    ("L6 配置面", DIM_CONFIG, None, None),
)


# 每层的状态(2026-12-01,v1.5.5 降噪):现场噪音报告 N4 —— 6 个库的内存分析开头逐层列 ✓ / ✗、
# 采不到的层与「查到了但没有数据」的层在后面各层明细里又各说一遍。改成:有数据的一行、没数据的一行、
# 采不到的按原因合并进「无法查询的部分」;各层明细只展开有数据的层。「没有数据不代表没问题」只说一次。
_OK, _EMPTY, _BLIND = "ok", "empty", "blind"


def _layer_status(ev: MemEvidence) -> list:
    """[(层名, 状态, 说明)],按 L1–L6 顺序。说明:有数据 = 数据来源;没数据 / 采不到 = 原因。"""
    by_dim = {d.dimension: d for d in ev.dims}
    out = []
    for label, dim, slot, reason_key in _LAYER_ROWS:
        reason = ev.capability.reasons.get(reason_key) if reason_key else None
        vi = ev.catalog.get(slot) if slot else None
        if reason:
            status = (_BLIND, reason)
        elif vi is not None and not vi.available:
            status = (_BLIND, vi.reason)
        else:
            status = (_OK, vi.name if vi is not None else "pg_settings")
        d = by_dim.get(dim)
        if status[0] == _OK and d is not None and not d.available:
            status = (_BLIND, d.note or "原因不明")
        elif status[0] == _OK and d is not None and not d.rows and not d.headline:
            status = (_EMPTY, d.note or "无数据")
        out.append((label, status[0], status[1]))
    return out


def _capability_block(ev: MemEvidence) -> str:
    layers = _layer_status(ev)
    ok = ["%s（%s）" % (label, why) for label, st, why in layers if st == _OK]
    empty = ["%s（%s）" % (label, why) for label, st, why in layers if st == _EMPTY]
    blind = [(label, why) for label, st, why in layers if st == _BLIND]
    lines = ["## 能力与视图探测", "", "- 有数据：" + ("、".join(ok) if ok else "无")]
    if empty:
        lines.append("- 查到了但没有数据：" + "、".join(empty))
    if blind:
        lines.append("- 采不到：%s（原因见「无法查询的部分」）" % "、".join(label for label, _w in blind))
    if empty or blind:
        lines += ["", "> 没有数据、采不到的层**不代表那一层没有问题**。"]
    return "\n".join(lines) + "\n" + limits.unavailable_section(blind, total=len(layers))


def _findings_block(ev: MemEvidence) -> str:
    findings = sorted(ev.findings, key=lambda f: -int(f.severity))
    if not findings:
        return "## Deterministic Findings\n\n未发现越过阈值的内存问题。\n"

    body = [[f.severity.label(), f.code, f.dimension, f.metric, f.value,
             f.threshold] for f in findings]
    out = ["## Deterministic Findings", "",
           render.table(["级别", "代码", "层", "指标", "实测值", "阈值"], body), ""]
    for f in findings:
        out.append(f"- **{f.code}**（{f.severity.label()}）：{f.evidence}")
    return "\n".join(out) + "\n"


def _dim_block(d) -> str:
    """只展开有数据的层;不可用、没数据的层已经在「能力与视图探测」里合并说过,这里不再各说一遍。"""
    if not d.available or (not d.rows and not d.headline):
        return ""
    out = [f"## {d.dimension}", ""]
    if d.headline:
        out.append(d.headline + "\n")
    if d.note:                      # a resolvable-but-empty layer must explain itself
        out.append(f"> {d.note}\n")
    if d.headers and d.rows:
        out.append(render.table(d.headers, [[str(c) for c in r] for r in d.rows]))
    elif not d.rows:
        out.append("（无数据）\n")
    return "\n".join(out)


def render_markdown(ev: MemEvidence) -> str:
    parts = [
        f"# 动态内存分析（{ev.mode}）\n",
        f"- 连接：`{ev.conn}`",
        f"- 范围：{ev.target}",
        f"- 总体：{ev.overall.label()}\n",
    ]
    if ev.notes:
        parts.append("\n".join(f"> 注：{n}" for n in ev.notes) + "\n")
    parts.append(_capability_block(ev))
    parts.append(_findings_block(ev))
    # 本行知识库对每条发现怎么说 —— 紧跟在确定性发现之后、各层明细之前(与 health 同一位置):
    # 处置建议以本行先例为首选依据,不能让读者看完通用分析再想起它。JSON 输出不带(形状不变)。
    parts.append(kbsection.markdown(ev.findings))
    parts += [b for b in (_dim_block(d) for d in ev.dims) if b]
    return "\n".join(parts)


def render_json(ev: MemEvidence) -> str:
    return json.dumps(ev.to_dict(), ensure_ascii=False, indent=2)
