"""把交付的全量白名单 DML 导成 mock 的白名单 sqlite,与现场「按交付 DML 导入 script_config」同一口径。

    python3 -I wl_import.py --engine <引擎目录> --dml scripts.sql [--api-dml scripts-api.sql] --db <输出.db>
                            [--registry <registry 目录>]

- 两份 DML:scripts.sql(诊断脚本)与 scripts-api.sql(v1.7.0 管控 API 登记,script_type = 'API',同一张表)。
  先 SQL 后 API,id 按这个顺序从 1 接着编号(与 grmp_register「先 SQL 后 API」一致);不给 --api-dml 就没有 API 条目。
  scripts-api.sql 里只能是 API 条目;两份里同名报错。
- 只收 scene = 'AGENT' 的 INSERT;列名必须是行方 script_config 的列(多一列 uuid,mock 的表里没有,丢掉)。
- id 的 grmp.script_config_seq.nextval 按上面的顺序编号;now() 取导入时刻;uuid() 丢掉。其余非字符串值只认
  NULL 与整数,别的写法直接报错(交付文件不该有)。同名出现两次报错。
- 只读标记(mock 自己的概念,DML 里没有):SQL 脚本按名字取 registry 里的 readonly,遍历用产品的
  common.grmp.registry.sql_yaml_paths(跳过 api/ 下的管控 API 登记);registry 里没有的、以及全部 API 条目按只读。
- 导完逐条读回核对类型、正文、参数定义、执行库与 DML 逐字一致,API 条目另核对能还原成登记(mock 按它转发);
  对不上就失败(mock 对外给的定义必须就是交付的那份)。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import pathlib
import re
import sqlite3
import sys
from typing import Callable, Dict, List, Optional, Sequence, Tuple

SCENE = "AGENT"
API_TYPE = "API"
INSERT = re.compile(r"INSERT\s+INTO\s+grmp\.script_config\s*\(([^)]*)\)\s*VALUES\s*\(", re.I)
DROPPED = ("uuid",)
CALLS = {"grmp.script_config_seq.nextval": "id", "now()": "now", "uuid()": None}
INTEGER = re.compile(r"-?\d+")


class DmlError(ValueError):
    """交付文件或导入结果有问题。"""


def _string(text: str, i: int) -> Tuple[str, int]:
    """text[i] 是 ';读到配对的 ','' 还原成 '。返回 (值, 下一位置)。"""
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


def values_at(text: str, start: int) -> Tuple[List[Tuple[bool, str]], int]:
    """VALUES ( 之后到配对的 ):[(是否字符串, 值)]。字符串外的原文去空白;括号只在函数调用里出现。"""
    vals: List[Tuple[bool, str]] = []
    cur, is_str, depth, i = "", False, 0, start
    while i < len(text):
        c = text[i]
        if c == "'":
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
    if raw in CALLS:
        return ("@", CALLS[raw])
    raise DmlError("%s 列的值 %r 不认识(只认字符串、NULL、整数与 %s)" % (col, raw, "、".join(CALLS)))


def parse_dml(text: str) -> List[Dict[str, object]]:
    """scripts.sql → 按文件顺序的行(列名 → 值;函数调用记成 ("@", 含义))。"""
    rows, seen = [], set()
    for m in INSERT.finditer(text):
        cols = [c.strip().strip('"') for c in m.group(1).split(",")]
        vals, _ = values_at(text, m.end())
        if len(vals) != len(cols):
            raise DmlError("列数 %d 与值数 %d 不符:%s" % (len(cols), len(vals), text[m.start():m.start() + 120]))
        row = {c: _value(c, s, v) for c, (s, v) in zip(cols, vals)}
        if row.get("scene") != SCENE:
            continue
        name = str(row.get("script_name") or "")
        if not name or name in seen:
            raise DmlError("脚本名为空或重复:%r" % name)
        seen.add(name)
        rows.append(row)
    if not rows:
        raise DmlError("没有解析出任何 scene='AGENT' 的脚本")
    return rows


def _resolve(row: Dict[str, object], col: str, index: int, now: str):
    v = row.get(col)
    if isinstance(v, tuple):
        return {"id": str(index), "now": now}[v[1]]
    if col == "id" and v is not None:
        return str(v)
    return v


def is_api_row(row: Dict[str, object]) -> bool:
    return str(row.get("script_type") or "").upper() == API_TYPE


def combine(sql_rows: Sequence[Dict[str, object]], api_rows: Sequence[Dict[str, object]]) -> List[Dict[str, object]]:
    """先 SQL 后 API 拼成一份(id 按这个顺序接着编号)。API 那份里混了非 API 条目、两份同名都报错。"""
    wrong = [str(r["script_name"]) for r in api_rows if not is_api_row(r)]
    if wrong:
        raise DmlError("API 登记 DML 里有不是 script_type='API' 的条目:%s" % ", ".join(wrong[:5]))
    clash = sorted({str(r["script_name"]) for r in sql_rows} & {str(r["script_name"]) for r in api_rows})
    if clash:
        raise DmlError("两份 DML 里都有这些名字:%s" % ", ".join(clash[:5]))
    return list(sql_rows) + list(api_rows)


def legacy_sql_paths(root: pathlib.Path) -> List[pathlib.Path]:
    """1.7.0 以前的引擎没有 sql_yaml_paths;那时 registry 里也没有 api/,全部 *.yaml 就是 SQL 脚本。"""
    return sorted(pathlib.Path(root).rglob("*.yaml"))


def sql_paths_of(reg_mod) -> Callable[[pathlib.Path], List[pathlib.Path]]:
    """产品的 common.grmp.registry.sql_yaml_paths(跳过 api/ 下的管控 API 登记);老引擎没有它时用 legacy_sql_paths。"""
    return getattr(reg_mod, "sql_yaml_paths", None) or legacy_sql_paths


def readonly_flags(registry: Optional[pathlib.Path], sc,
                   sql_paths: Callable[[pathlib.Path], List[pathlib.Path]]) -> Dict[str, bool]:
    """SQL 脚本名 → registry 里的 readonly。API 登记不在里面(一律只读;DML 里不在这里的本来就按只读)。"""
    if registry is None:
        return {}
    return {r.script_name: bool(r.readonly) for r in (sc.load_script(p) for p in sql_paths(registry))}


def check_columns(rows: Sequence[Dict[str, object]], cols: Sequence[str]) -> None:
    """每一行的列都得是 script_config 的列(外加要丢掉的 uuid),一列不少。"""
    for row in rows:
        extra, lack = sorted(set(row) - set(cols) - set(DROPPED)), sorted(set(cols) - set(row))
        if extra or lack:
            raise DmlError("%s 的列与 script_config 不一致:多 %s,少 %s" % (row.get("script_name"), extra, lack))


def write_store(db: pathlib.Path, rows: Sequence[Dict[str, object]], flags: Dict[str, bool], store_mod, sc) -> None:
    cols = list(sc.SCRIPT_CONFIG_COLUMNS)
    check_columns(rows, cols)
    store_mod.ScriptStore(db)                                   # 建表(与 mock 读的是同一份表结构)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    quoted = ", ".join('"%s"' % c for c in cols)
    sql = "INSERT INTO script_config (%s) VALUES (%s)" % (quoted, ", ".join("?" * len(cols)))
    con = sqlite3.connect(str(db))
    try:
        for i, row in enumerate(rows, 1):
            con.execute(sql, [_resolve(row, c, i, now) for c in cols])
            con.execute("INSERT INTO script_local (script_name, readonly) VALUES (?, ?)",
                        (row["script_name"], 1 if flags.get(str(row["script_name"]), True) else 0))
        con.commit()
    finally:
        con.close()


def _row_problem(row: Dict[str, object], rec, check_api) -> Optional[str]:
    name = row["script_name"]
    got = None if rec is None else (rec.script_type, rec.script_content, rec.parameter_config, rec.database_type)
    want = (row["script_type"], row["script_content"], row["parameter_config"], row["database_type"])
    if got != want:
        return "%s:读回 %r,应为 %r" % (name, got and tuple(str(x)[:60] for x in got), want)
    if check_api is not None and is_api_row(row):
        try:
            check_api(rec)
        except Exception as exc:  # noqa: BLE001  登记还原失败的各种原因都要报出来
            return "%s:读回的管控 API 条目还原不成登记:%s" % (name, exc)
    return None


def verify(db: pathlib.Path, rows: Sequence[Dict[str, object]], store_mod, check_api=None) -> List[str]:
    """读回核对:mock 给出的类型、正文、参数定义、执行库与 DML 逐字一致;API 条目另用 check_api
    (common.grmp.api_entry.entry_from_record)核对能还原成登记。返回对不上的说明。"""
    store = store_mod.ScriptStore(db)
    bad = [p for p in (_row_problem(r, store.find_by_name(str(r["script_name"])), check_api) for r in rows) if p]
    if len(store.list_all()) != len(rows):
        bad.append("有效脚本 %d 条,DML %d 条" % (len(store.list_all()), len(rows)))
    return bad


def api_checker(rows: Sequence[Dict[str, object]]):
    """有 API 条目时返回 entry_from_record(引擎里没有它就报错);没有返回 None。"""
    if not any(is_api_row(r) for r in rows):
        return None
    try:
        from common.grmp.api_entry import entry_from_record  # noqa: E402  (引擎目录已在 sys.path)
    except ImportError as exc:
        raise DmlError("引擎里没有 common/grmp/api_entry.py,导不了管控 API 条目:%s" % exc) from exc
    return entry_from_record


def load_rows(dml: pathlib.Path, api_dml: Optional[pathlib.Path]) -> Tuple[List[Dict[str, object]], List[str]]:
    """(先 SQL 后 API 的行, 各文件 sha256 前 16 位)。"""
    raws = [dml.read_bytes()] + ([api_dml.read_bytes()] if api_dml else [])
    rows = parse_dml(raws[0].decode("utf-8"))
    if api_dml:
        rows = combine(rows, parse_dml(raws[1].decode("utf-8")))
    return rows, [hashlib.sha256(r).hexdigest()[:16] for r in raws]


def summary(rows: Sequence[Dict[str, object]], flags: Dict[str, bool], digests: Sequence[str]) -> str:
    names = {str(r["script_name"]) for r in rows}
    n_api = sum(1 for r in rows if is_api_row(r))
    writable = sorted(n for n, ro in flags.items() if not ro and n in names)
    unknown = sum(1 for r in rows if not is_api_row(r) and r["script_name"] not in flags)
    listed = (" " + " ".join(writable)) if writable else ""
    return ("白名单:%d 条(SQL %d 条、管控 API %d 条;交付 DML sha256 %s);可写 %d 条%s;"
            "registry 里没有、按只读的 SQL %d 条(API 条目一律只读)"
            % (len(rows), len(rows) - n_api, n_api, " / ".join(digests), len(writable), listed, unknown))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="交付白名单 DML → mock 白名单 sqlite")
    ap.add_argument("--engine", required=True, help="引擎目录(含 grmp_middleware 与 common)")
    ap.add_argument("--dml", required=True, help="诊断脚本的交付 DML(scripts.sql)")
    ap.add_argument("--api-dml", default=None,
                    help="管控 API 登记的交付 DML(scripts-api.sql);接在 --dml 后面导入,id 接着编号。不给就没有 API 条目")
    ap.add_argument("--db", required=True)
    ap.add_argument("--registry", default=None, help="取 SQL 脚本的只读标记用;不给则全部按只读")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    sys.path.insert(0, args.engine)
    from common.grmp import registry as reg_mod, script as sc   # noqa: E402
    from grmp_middleware.grmp_mock import store as store_mod   # noqa: E402
    db = pathlib.Path(args.db)
    if db.exists():
        print("输出库已存在,不覆盖:%s" % db, file=sys.stderr)
        return 2
    try:
        rows, digests = load_rows(pathlib.Path(args.dml), pathlib.Path(args.api_dml) if args.api_dml else None)
        registry = pathlib.Path(args.registry) if args.registry else None
        flags = readonly_flags(registry, sc, sql_paths_of(reg_mod))
        check_api = api_checker(rows)
        write_store(db, rows, flags, store_mod, sc)
        bad = verify(db, rows, store_mod, check_api)
    except DmlError as exc:
        print("导入失败:%s" % exc, file=sys.stderr)
        return 1
    if bad:
        print("导入后核对不一致:\n  " + "\n  ".join(bad), file=sys.stderr)
        return 1
    print(summary(rows, flags, digests))
    return 0


if __name__ == "__main__":
    sys.exit(main())
