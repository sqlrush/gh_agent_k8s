"""三级申请的登记语句能不能导入:按交付白名单 DML 的同一口径解析,导进一个临时 sqlite 再读回核对(只用标准库)。

口径与回放镜像导白名单的 env/grmp-replay-image/wl_import.py 一致:只认
INSERT INTO grmp.script_config (列…) VALUES (…);,值只能是字符串、NULL、整数与 grmp.script_config_seq.nextval /
now() / uuid() 三种调用;列必须恰好是 script_config 的列外加 uuid(列名取被测镜像里的 common/grmp/script.py,
找不到时用本文件里的同一份)。另外核对:scene = 'AGENT'、script_type = 'SQL'、脚本名以 ext. 开头、
parameter_config 是 JSON 列表、正文里的 {{参数}} 都在参数声明里。
验证器跑在被测容器里,那里没有 grmp_middleware;真正的 `grmp_register --import-dml` 由宿主上的汇总脚本
(release-e2e/v171/logs/wl_summary.py)对每个 trial 的登记语句再导一遍,两边结论应一致。
"""
from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

INSERT = re.compile(r"INSERT\s+INTO\s+grmp\.script_config\s*\(([^)]*)\)\s*VALUES\s*\(", re.I)
CALLS = {"grmp.script_config_seq.nextval": "id", "now()": "now", "uuid()": "uuid"}
INTEGER = re.compile(r"-?\d+")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
ROUTE_PARAMS = ("dbName",)
FALLBACK_COLUMNS = ("id", "script_type", "script_name", "database_type", "refered_appbusiness", "kernel_version",
                    "region", "deployment_form", "execute_node_type", "cluster_deployment_mode", "script_content",
                    "parameter_config", "scene", "is_valid", "create_user", "create_time", "last_modify_user",
                    "last_modify_time", "is_asyn", "extend", "compliance_mode")
SCRIPT_PY = ("common", "grmp", "script.py")


class DmlError(ValueError):
    """登记语句导不进去的原因。"""


def _script_py_candidates() -> List[Path]:
    out = []
    for base in (os.environ.get("GSDB_SKILLS_DIR"), "/data/config/opencode/skills", "/opt/agent/config/opencode/skills"):
        if base:
            out.append(Path(base).joinpath(*SCRIPT_PY))
    here = Path(__file__).resolve()
    out += [p.joinpath("agent", *SCRIPT_PY) for p in list(here.parents)[:6]]
    return out


def script_columns() -> Tuple[Tuple[str, ...], str]:
    """(script_config 的列, 出处)。按文件读 SCRIPT_CONFIG_COLUMNS 的字面量,不导入产品代码。"""
    for path in _script_py_candidates():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if isinstance(target, ast.Name) and target.id == "SCRIPT_CONFIG_COLUMNS":
                return tuple(ast.literal_eval(node.value)), str(path)
    return FALLBACK_COLUMNS, "内置列表"


def _string(text: str, i: int) -> Tuple[str, int]:
    out, j = [], i + 1
    while True:
        k = text.find("'", j)
        if k < 0:
            raise DmlError("字符串字面量没有闭合(偏移 %d)" % i)
        out.append(text[j:k])
        if text.startswith("''", k):
            out.append("'")
            j = k + 2
            continue
        return "".join(out), k + 1


def _values(text: str, start: int) -> Tuple[List[Tuple[bool, str]], int]:
    vals, cur, is_str, depth, i = [], "", False, 0, start
    while i < len(text):
        c = text[i]
        if c == "'" and not is_str:
            if cur.strip():
                raise DmlError("字符串字面量前有前缀(偏移 %d)" % i)
            cur, i = _string(text, i)
            is_str = True
            continue
        if c in ",)" and depth == 0:
            vals.append((is_str, cur if is_str else cur.strip()))
            cur, is_str = "", False
            if c == ")":
                return vals, i + 1
        elif is_str and not c.isspace():
            raise DmlError("字符串字面量后有多余内容(偏移 %d)" % i)
        elif not is_str:
            depth += {"(": 1, ")": -1}.get(c, 0)
            cur += c
        i += 1
    raise DmlError("VALUES 没有闭合")


def _value(col: str, is_str: bool, raw: str):
    if is_str:
        return raw
    if raw.upper() == "NULL":
        return None
    if INTEGER.fullmatch(raw):
        return int(raw)
    if raw.lower() in CALLS:
        return ("@", CALLS[raw.lower()])
    raise DmlError("%s 列的值 %r 不认识(只认字符串、NULL、整数与 %s)" % (col, raw, "、".join(CALLS)))


def parse(text: str) -> List[Dict[str, object]]:
    """登记语句 → 行(列名 → 值;三种调用记成 ("@", 含义))。一条都没有就报错。"""
    rows = []
    for m in INSERT.finditer(text or ""):
        cols = [c.strip().strip('"') for c in m.group(1).split(",")]
        vals, _ = _values(text, m.end())
        if len(vals) != len(cols):
            raise DmlError("列数 %d 与值数 %d 不符" % (len(cols), len(vals)))
        rows.append({c: _value(c, s, v) for c, (s, v) in zip(cols, vals)})
    if not rows:
        raise DmlError("没有 INSERT INTO grmp.script_config 语句")
    return rows


def _check_row(row: Dict[str, object], cols: Sequence[str]) -> List[str]:
    problems = []
    extra, lack = sorted(set(row) - set(cols) - {"uuid"}), sorted(set(cols) - set(row))
    if extra or lack or "uuid" not in row:
        problems.append("列与 script_config(%d 列)+ uuid 不一致:多 %s,少 %s%s"
                        % (len(cols), extra, lack, "" if "uuid" in row else ",缺 uuid"))
    for col, want in (("scene", "AGENT"), ("script_type", "SQL")):
        if row.get(col) != want:
            problems.append("%s 应为 %r,是 %r" % (col, want, row.get(col)))
    if not str(row.get("script_name") or "").startswith("ext."):
        problems.append("脚本名应以 ext. 开头:%r" % row.get("script_name"))
    problems += _check_params(str(row.get("script_content") or ""), row.get("parameter_config"))
    return problems


def _check_params(content: str, config) -> List[str]:
    if not content.strip():
        return ["script_content 为空"]
    try:
        params = json.loads(str(config)) if config else []
    except ValueError:
        return ["parameter_config 不是 JSON:%r" % str(config)[:80]]
    if not isinstance(params, list) or not all(isinstance(p, dict) and p.get("key") for p in params):
        return ["parameter_config 应是带 key 的对象列表:%r" % str(config)[:80]]
    declared = {str(p["key"]) for p in params}
    used = set(PLACEHOLDER.findall(content))
    out = []
    if used - declared:
        out.append("正文用到的参数没有声明:%s" % sorted(used - declared))
    if declared - used - set(ROUTE_PARAMS):
        out.append("声明了正文没用到的参数:%s" % sorted(declared - used - set(ROUTE_PARAMS)))
    return out


def _resolve(value, index: int, now: str):
    if isinstance(value, tuple):
        return {"id": index, "now": now, "uuid": "uuid-%d" % index}[value[1]]
    return value


def import_into(db: Path, text: str, cols: Optional[Sequence[str]] = None) -> List[Dict[str, object]]:
    """解析、核对并导进 db(新建表 script_config),读回返回各行;有问题抛 DmlError(列出全部问题)。"""
    cols = tuple(cols or script_columns()[0])
    rows = parse(text)
    problems = ["%s:%s" % (r.get("script_name"), p) for r in rows for p in _check_row(r, cols)]
    if problems:
        raise DmlError(";".join(problems))
    con = sqlite3.connect(str(db))
    try:
        con.execute("CREATE TABLE script_config (%s)" % ", ".join('"%s"' % c for c in cols))
        sql = "INSERT INTO script_config (%s) VALUES (%s)" % (", ".join('"%s"' % c for c in cols), ", ".join("?" * len(cols)))
        for i, row in enumerate(rows, 1):
            con.execute(sql, [_resolve(row[c], i, "2026-01-01 00:00:00") for c in cols])
        con.commit()
        got = [dict(zip(cols, r)) for r in con.execute("SELECT * FROM script_config ORDER BY id")]
    except sqlite3.Error as exc:
        raise DmlError("导入临时 sqlite 失败:%s" % exc) from exc
    finally:
        con.close()
    if len(got) != len(rows) or any(g["script_content"] != r["script_content"] for g, r in zip(got, rows)):
        raise DmlError("读回与登记语句不一致")
    return got
