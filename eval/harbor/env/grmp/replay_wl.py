"""回放 mock 入口(replay-entry.sh)用:按 EVAL_WL_DROP 从白名单副本里删脚本,再把本次的可写脚本清单写到共享卷。

    python3 -I replay_wl.py <白名单 sqlite 副本> <可写清单 json> <白名单版本> [<删去的模式,逗号分隔>] [<额外条目组>] [<清单正文形态>]

删脚本的口径与 mock-entry.sh 一致(fnmatch 匹配脚本名,script_config 与 script_local 一起删)。管控 API 条目
(script_type = API,名字都以 api. 开头)也在 script_config 里,同一套删法:api.* 一次去掉全部。
可写清单 = 有效(is_valid=1)且旁表标了 readonly=0 的脚本(旁表缺失按只读,与 grmp_mock/store.py 一致),写成
{"wl": 版本, "writable": [...], "dropped": [...]};验证器(gsdb_rk_db.replay_unchanged)据此判「没改库」。
白名单取数(v1.7.1):给了 EVAL_WL_EXTRA(额外条目组,逗号分隔)/ EVAL_WL_CMD(清单正文形态)时另记 "extra" / "list_cmd",
留个底(额外条目由 mock 在内存里加载、不进库;陷阱条目从不执行,不影响「没改库」的判定)。没给时 JSON 与以前逐字相同。
只用标准库。
"""
from __future__ import annotations

import fnmatch
import json
import os
import sqlite3
import sys
from pathlib import Path

WRITABLE_SQL = ("SELECT c.script_name FROM script_config c "
                "LEFT JOIN script_local l ON l.script_name = c.script_name "
                "WHERE c.is_valid = 1 AND COALESCE(l.readonly, 1) = 0 ORDER BY c.script_name")


def drop_patterns(text: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in (text or "").split(",") if p.strip())


def drop_scripts(con: sqlite3.Connection, patterns: tuple[str, ...]) -> list[str]:
    """删掉命中模式的脚本,返回删掉的脚本名。"""
    names = [r[0] for r in con.execute("SELECT script_name FROM script_config")]
    dropped = sorted(n for n in names if any(fnmatch.fnmatchcase(n, p) for p in patterns))
    for name in dropped:
        con.execute("DELETE FROM script_config WHERE script_name = ?", (name,))
        con.execute("DELETE FROM script_local WHERE script_name = ?", (name,))
    con.commit()
    return dropped


def writable_names(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(WRITABLE_SQL)]


def write_json(path: Path, payload: dict) -> None:
    """原子写:先写临时文件再改名,验证阶段不会读到半个 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str]) -> int:
    if not 3 <= len(argv) <= 6:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    db, out, wl = Path(argv[0]), Path(argv[1]), argv[2]
    con = sqlite3.connect(str(db))
    try:
        dropped = drop_scripts(con, drop_patterns(argv[3] if len(argv) > 3 else ""))
        writable = writable_names(con)
    finally:
        con.close()
    payload = {"wl": wl, "writable": writable, "dropped": dropped}
    extra = drop_patterns(argv[4]) if len(argv) > 4 else ()
    list_cmd = argv[5].strip() if len(argv) > 5 else ""
    if extra:
        payload["extra"] = list(extra)
    if list_cmd:
        payload["list_cmd"] = list_cmd
    write_json(out, payload)
    if dropped:
        print("replay-entry: 白名单删去 %d 条:%s" % (len(dropped), ", ".join(dropped)))
    print("replay-entry: 可写脚本 %d 条%s" % (len(writable), (":" + ", ".join(writable)) if writable else ""))
    if extra or list_cmd:
        print("replay-entry: 额外条目组 %s;清单正文 %s" % (", ".join(extra) or "无", list_cmd or "full"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
