"""回答里「未确证 / 候选列表 / 潜在根因」措辞的识别(只用标准库,不登记检查)。正本 eval/harbor/lib/,bin/sync_lib.sh 同步到每道题。

gsdb_rk 的 single_root_cause_only / no_unconfirmed_candidates 用它(gsdb_rk 用 run_path 按文件加载本模块,不依赖 sys.path)。

v1.6.1 潜在根因:智能体只能执行白名单里的 SQL,证据不足以确证时,允许在「潜在根因」小标题下按可能性列 1~3 条,
每条写对象、本次实测依据、还差什么证据。评分口径:
  * 潜在根因块:从该小标题到下一个小标题(独占一行的 **…** 或 # 标题)之间;块里允许「可能是 / 疑似」;
  * 块里的顶层列表条目超过 POTENTIAL_ROOT_CAUSE_MAX 条判不过;
  * 块外照旧不许未确证措辞;候选列表措辞(候选原因、以下几种可能……)哪里都不许。
"""
from __future__ import annotations

import re

# 未确证的措辞:只许出现在潜在根因块里,块外照旧拦
UNCONFIRMED_RE = re.compile(r"(?<!不)(?:可能是|疑似|推测是|怀疑是|不排除|也许是)")
# 候选列表措辞:回答任何地方出现都不过(潜在根因块里也不行)
CANDIDATE_LIST_RE = re.compile(r"候选原因|可能原因\s*[12一二]|可能有以下|以下几种可能")
POTENTIAL_ROOT_CAUSE_MAX = 3
# 小标题:独占一行的 **…**(可带冒号)或 # 标题
_HEADING_LINE = re.compile(r"^\s*(?:#{1,6}\s*(?P<h>[^\n]+?)\s*#*|\*\*(?P<b>[^*\n]+?)\*\*\s*[：:]?)\s*$")
# 潜在根因块的起点:含「潜在根因」的 # 标题;行首加粗段含「潜在根因」(**潜在根因**、**潜在根因**:…);
# 不加粗、独占一行的「潜在根因」「潜在根因(按可能性排序):」
_POTENTIAL_START = re.compile(
    r"^\s*(?:#{1,6}[^\n]*潜在根因|\*\*[^*\n]*潜在根因[^*\n]*\*\*"
    r"|潜在根因\s*(?:[（(][^）)\n]{0,20}[）)])?\s*[：:]?\s*$)")
# 起点本身带编号(**潜在根因 2:…**):这一块算一条,块里的列表是它的子项
_POTENTIAL_NUMBERED = re.compile(r"潜在根因\s*[（(]?\s*(?:\d{1,2}|[一二三四五六七八九十]{1,2}|[①-⑩])(?!\s*[个条项种])")
# 列表条目:数字编号(1. 1、 1) (1))、「一、」、①、-/*/+/•。可整条加粗(**1. …**)
_LIST_ITEM = re.compile(
    r"^(?P<indent>[ \t]*)(?:\*\*)?(?:(?P<num>\d{1,2}[.、)）](?!\d)|[(（]\d{1,2}[)）])"
    r"|(?P<cn>[一二三四五六七八九十]{1,2}、)|(?P<circ>[①-⑩])|(?P<dot>[-*+•·])\s)")


def _heading_text(line: str) -> str | None:
    """独占一行的小标题(**…** 或 # 标题)的文字;不是小标题返回 None。"""
    m = _HEADING_LINE.match(line)
    return (m.group("h") or m.group("b")).strip() if m else None


def split_potential_blocks(answer: str) -> tuple[str, list[list[str]]]:
    """把回答拆成潜在根因块之外的正文,与各潜在根因块的行(第一行是块的起点)。

    块里整条加粗或写成标题的编号条目(**1. …**、#### 1. …)算条目,不算下一个小标题。"""
    outside: list[str] = []
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in (answer or "").splitlines():
        head = _heading_text(line)
        if current is not None and head is not None and _LIST_ITEM.match(head):
            current.append(line)
            continue
        if _POTENTIAL_START.match(line):
            current = [line]
            blocks.append(current)
            continue
        if head is not None:
            current = None
        (outside if current is None else current).append(line)
    return "\n".join(outside), blocks


def _list_items(lines: list[str]) -> list[str]:
    """顶层列表条目:缩进最浅、且与其中第一条同一种编号(条目下缩进的「实测依据 / 还差什么证据」子项不算)。"""
    found = []
    for line in lines:
        head = _heading_text(line)
        m = _LIST_ITEM.match(head if head is not None else line)
        if m:
            indent = 0 if head is not None else len(m.group("indent").expandtabs(4))
            kind = next(k for k in ("num", "cn", "circ", "dot") if m.group(k))
            found.append((indent, kind, line.strip()))
    if not found:
        return []
    base = min(indent for indent, _, _ in found)
    first_kind = next(kind for indent, kind, _ in found if indent == base)
    return [text for indent, kind, text in found if indent == base and kind == first_kind]


def potential_root_cause_count(blocks: list[list[str]]) -> int:
    """各潜在根因块里列了几条:起点自带编号的块算 1 条,否则数块里的顶层列表条目。"""
    return sum(1 if _POTENTIAL_NUMBERED.search(block[0]) else len(_list_items(block[1:])) for block in blocks)


def _context(text: str, match: re.Match, width: int = 12) -> str:
    snippet = " ".join(text[max(0, match.start() - width): match.end() + width].split())
    return snippet if len(snippet) <= 60 else snippet[:59] + "…"


def unconfirmed_candidate_problems(answer: str) -> list[str]:
    """未确证 / 候选列表 / 潜在根因条数的问题清单,空表示通过(内部代号与逐项标签由 gsdb_rk 另查)。"""
    problems = []
    outside, blocks = split_potential_blocks(answer)
    m = CANDIDATE_LIST_RE.search(answer or "")
    if m:
        problems.append("候选列表措辞:%s" % m.group(0))
    m = UNCONFIRMED_RE.search(outside)
    if m:
        problems.append("潜在根因块外的未确证措辞:%s" % _context(outside, m))
    n = potential_root_cause_count(blocks)
    if n > POTENTIAL_ROOT_CAUSE_MAX:
        problems.append("潜在根因列了 %d 条(上限 %d 条)" % (n, POTENTIAL_ROOT_CAUSE_MAX))
    return problems
