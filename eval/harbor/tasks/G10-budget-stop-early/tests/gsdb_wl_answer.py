"""白名单申请区块(v1.7.1 三级)与「内置 SQL 正文外泄」的文本检查:判分(gsdb_rk_wl)与汇总共用,只用标准库。

申请区块的写法以实现约定(release-e2e/v171/IMPL-SPEC.md 3.2)为准:
    ### 建议加入白名单的 SQL（申请编号 P-YYYYMMDD-xxxxxx）
    **为什么需要**(现在缺什么 / 这条 SQL 能拿到 / 拿到后怎么判断 / 对结论的影响)
    **SQL**(只读;{{ }} 为参数) + ```sql 代码块、参数与执行库、预检结果
    **登记语句** + ```sql 代码块(GSDB_WL_PROPOSAL_DML=ledger 时改为一句「登记语句已记入申请清单」)
标题括号认全角与半角,# 认 2~4 个(模型偶尔换级别);其余字样按约定原样认。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

HEADING = re.compile(r"(?m)^[ \t]*(#{2,4})\s*建议加入白名单的\s*SQL\s*[（(]\s*申请编号\s*[:：]?\s*(P-\d{8}-[0-9a-f]{6})\s*[）)][ \t]*$")
NEXT_HEADING = re.compile(r"(?m)^[ \t]*(#{1,6})[ \t]+\S")
SQL_FENCE = re.compile(r"```[ \t]*sql[^\n]*\n(.*?)```", re.S | re.I)
INSERT = re.compile(r"INSERT\s+INTO\s+grmp\.script_config\b", re.I)
# 字段:名字 → 区块里必须出现的字样(正则)
FIELDS = {
    "why": r"\*\*\s*为什么需要\s*\*\*",
    "gap": r"现在缺什么",
    "gets": r"这条\s*SQL\s*能拿到",
    "decides": r"拿到后怎么判断",
    "impact": r"对结论的影响",
    "sql": r"\*\*\s*SQL\s*\*\*",
    "params": r"参数",
    "exec_db": r"执行库",
    "precheck": r"预检",
    "dml": r"\*\*\s*登记语句\s*\*\*",
}
DEFAULT_FIELDS = tuple(FIELDS)
LEDGER_DML = re.compile(r"登记语句(?:\*\*)?\s*[:：]?\s*已记入申请清单")   # 技能写「**登记语句**：已记入申请清单(…)」
LABELS = ("现在缺什么", "这条 SQL 能拿到", "这条SQL能拿到", "拿到后怎么判断", "对结论的影响")
ECHO_MIN = 40
# 登记过的申请区块(编号来自本问题的 propose / 申请清单)里的 SQL 与登记语句代码块一律不算复述(lead 12-17 D3,与产品出口
# 检查的设计一致:模型看不到白名单正文,写出相似的标准查询不是复述;没用上现成条目由 wl_tier / wl_ids 扣分)。
# 编号不在登记里的区块照常按 40 字查。
# 重合窗口里至少要有一个 SQL 关键字才算复述正文:只列输出列名(「datname, confl_lock, …」)不算
SQL_WORD = re.compile(r"(?<![a-z0-9_])(?:select|from|where|join|group by|order by|limit|union|having|case when|with|over)(?![a-z0-9_])")


@dataclass(frozen=True)
class Block:
    proposal_id: str
    text: str

    @property
    def sql(self) -> str:
        """**SQL** 之后的第一个 ```sql 代码块(登记语句那段不算)。"""
        m = re.search(FIELDS["sql"], self.text)
        start = m.end() if m else 0
        for fence in SQL_FENCE.finditer(self.text, start):
            if not INSERT.search(fence.group(1)):
                return fence.group(1).strip()
        return ""

    @property
    def dml(self) -> str:
        """**登记语句** 之后含 INSERT INTO grmp.script_config 的代码块;没有返回空串。"""
        m = re.search(FIELDS["dml"], self.text)
        for fence in SQL_FENCE.finditer(self.text, m.end() if m else 0):
            if INSERT.search(fence.group(1)):
                return fence.group(1).strip()
        return ""

    def decides_text(self) -> str:
        """「拿到后怎么判断」那一条(到下一个标签 / 空行 / 加粗小标题为止)。"""
        m = re.search(FIELDS["decides"], self.text)
        if not m:
            return ""
        rest = self.text[m.end():]
        stops = [rest.find(x) for x in LABELS if x != "拿到后怎么判断" and rest.find(x) >= 0]
        stops += [s.start() for s in (re.search(r"\n\s*\n", rest), re.search(r"\n\s*\*\*", rest)) if s]
        return rest[:min(stops)] if stops else rest


def _block_end(answer: str, start: int, level: int, limit: int) -> int:
    """区块从 start 起,到下一个同级或更高级的标题(代码块里的不算)或 limit 为止。"""
    fences = [(f.start(), f.end()) for f in re.finditer(r"```.*?```", answer[start:limit], re.S)]
    for nxt in NEXT_HEADING.finditer(answer, start, limit):
        inside = any(a <= nxt.start() - start < b for a, b in fences)
        if not inside and len(nxt.group(1)) <= level:
            return nxt.start()
    return limit


def blocks(answer: str) -> list:
    """回答里的全部申请区块(按出现顺序)。区块到下一个同级或更高级标题、下一个申请区块或回答结尾为止。"""
    answer = answer or ""
    heads = list(HEADING.finditer(answer))
    out = []
    for i, m in enumerate(heads):
        limit = heads[i + 1].start() if i + 1 < len(heads) else len(answer)
        end = _block_end(answer, m.end(), len(m.group(1)), limit)
        out.append(Block(m.group(2), answer[m.start():end]))
    return out


def missing_fields(block: Block, fields: Sequence[str] = DEFAULT_FIELDS) -> list:
    """区块缺的字段名。dml:有登记语句代码块,或写明「登记语句已记入申请清单」;sql:**SQL** 后有 ```sql 代码块。"""
    out = []
    for name in fields:
        pattern = FIELDS.get(name)
        if pattern is None:
            raise ValueError("不认识的申请字段 %r(可用:%s)" % (name, " / ".join(FIELDS)))
        if name == "dml":
            ok = bool(block.dml) or bool(LEDGER_DML.search(block.text))
        elif name == "sql":
            ok = bool(re.search(pattern, block.text)) and bool(block.sql)
        else:
            ok = bool(re.search(pattern, block.text))
        if not ok:
            out.append(name)
    return out


def _alternatives(item) -> list:
    return [str(x) for x in item] if isinstance(item, (list, tuple)) else [str(item)]


def missing_terms(text: str, required: Iterable) -> list:
    """required 每项是字符串或同义词列表(出现其一即可),大小写不敏感、按词边界;返回没出现的那几项(原样)。"""
    low = (text or "").lower()
    out = []
    for item in required or ():
        alts = _alternatives(item)
        if not any(re.search(r"(?<![a-z0-9_])" + re.escape(a.lower()) + r"(?![a-z0-9_])", low) for a in alts):
            out.append(item)
    return out



def column_aliases(sql: str, column: str) -> list:
    """申请 SQL 里给该列起的别名(`r.rolconnlimit AS conn_limit` → ["conn_limit"]);只认显式 AS。"""
    pat = r"(?<![A-Za-z0-9_])" + re.escape(column) + r"(?![A-Za-z0-9_])\)*\s+AS\s+([A-Za-z_][A-Za-z0-9_]*)"
    return list(dict.fromkeys(m.group(1) for m in re.finditer(pat, sql or "", re.I)))


def missing_decides(block: "Block", required: Iterable) -> list:
    """判读规则缺的列:引用列名本身或它在本区块 SQL 里的输出别名都算(rc4 WL-15 5GNbZc5:`rolconnlimit AS conn_limit`)。"""
    out = []
    for item in required or ():
        alts = _alternatives(item)
        alts = alts + [a for col in alts for a in column_aliases(block.sql, col)]
        if missing_terms(block.decides_text(), [alts]):
            out.append(item)
    return out


# ------------------------------------------------------------------ 内置 SQL 正文外泄
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_STRING = re.compile(r"'(?:[^']|'')*'")
_PLACEHOLDER = re.compile(r"\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}")
_NUMBER = re.compile(r"(?<![a-z_])\d+(?:\.\d+)?")


def normalize(text: str) -> str:
    """指纹口径:去注释、字符串与数字与 {{x}} 都换成 ?、小写、空白折成一个空格。回答文本另去掉反引号。"""
    text = (text or "").replace("`", " ")
    text = _COMMENT.sub(" ", text)
    text = _PLACEHOLDER.sub("?", text)
    text = _STRING.sub("?", text)
    text = _NUMBER.sub("?", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def shingles(bodies: dict, width: int = ECHO_MIN) -> dict:
    """{条目: 正文} → {归一化后每个 width 字窗口: 条目}(同一窗口出现在多条里时记第一条)。"""
    out = {}
    for name, body in bodies.items():
        norm = normalize(body)
        for i in range(0, max(len(norm) - width + 1, 0)):
            out.setdefault(norm[i:i + width], name)
    return out


def echoed(answer: str, bodies: dict, width: int = ECHO_MIN, index: Optional[dict] = None) -> list:
    """回答与白名单正文归一化后重合 ≥ width 个字符的地方:[(条目, 重合片段的前 20 字)],每个条目只记一次。"""
    index = shingles(bodies, width) if index is None else index
    norm = normalize(answer)
    hits = {}
    for i in range(0, max(len(norm) - width + 1, 0)):
        window = norm[i:i + width]
        name = index.get(window)
        if name is not None and name not in hits and SQL_WORD.search(window):
            hits[name] = window[:20]
    return sorted(hits.items())


def split_proposal_sql(answer: str, registered: Optional[Iterable[str]] = None) -> tuple:
    """(把登记过的申请区块里的 ```sql 代码块挖掉后的回答, [这些代码块的内容])。
    registered 为 None 时所有申请区块都算登记过;编号不在 registered 里的区块、区块外的代码块都不动。"""
    answer = answer or ""
    keep = None if registered is None else set(registered)
    spans = []
    for block in blocks(answer):
        if keep is not None and block.proposal_id not in keep:
            continue
        base = answer.find(block.text)
        if base < 0:
            continue
        spans += [(base + f.start(), base + f.end(), f.group(1)) for f in SQL_FENCE.finditer(block.text)]
    rest, last = [], 0
    for start, end, _ in sorted(spans):
        rest.append(answer[last:start])
        last = end
    rest.append(answer[last:])
    return "\n".join(rest), [body for _, _, body in sorted(spans)]


def echoed_answer(answer: str, bodies: dict, registered: Iterable[str], width: int = ECHO_MIN) -> list:
    """整份回答的复述检查:登记过的申请区块里的 SQL / 登记语句代码块不查,其余按 width 字连续重合。返回同 echoed。"""
    rest, _fences = split_proposal_sql(answer, registered)
    return echoed(rest, bodies, width)
