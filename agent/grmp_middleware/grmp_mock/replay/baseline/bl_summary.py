"""汇总 _summary.md:成功有行 / 成功 0 行 / 报错各多少,0 行与报错逐条列原因,另附列类型一览(各类型的渲染样例)。

按目录里现有的 JSON 汇总(--only 只重录几条时,其余沿用上次的结果)。
"""
from __future__ import annotations

import datetime
import json
import pathlib
from typing import Any, Dict, List, Mapping, Sequence, Tuple

# 0 行 / 报错的原因说明(看过录制结果后人工归因;录制脚本只能给出现象)。新出现的没写原因的标「待查」
_GAUSS_ONLY = "openGauss 5.0.3 没有%s(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录"
_WLM_EMPTY = ("openGauss-lite 单机内核不填%s:前置参数全开(enable_resource_track / use_workload_manager / "
              "resource_track_level=operator / resource_track_cost=10)、长查询正在跑也是 0 行;"
              "og5 上同样(见 skills/gaussdb-memanalyze/scripts/wlm.py)")
REASONS: Dict[str, str] = {
    "explain.runtime_plan": _GAUSS_ONLY % "函数 gs_get_explain",
    "explain.runtime_plan_int4": _GAUSS_ONLY % "函数 gs_get_explain",
    "health.xlog_by_session": _GAUSS_ONLY % " pg_stat_activity.xlog_quantity 列",
    "memanalyze.sql_mem_history": _GAUSS_ONLY % " statement_history.used_memory 列",
    "procinfo.source_adm": _GAUSS_ONLY % "视图 ADM_SOURCE",
    "proctune.source_adm": _GAUSS_ONLY % "视图 ADM_SOURCE",
    "vacuum.kernel_info": _GAUSS_ONLY % "函数 gs_get_kernel_info()",
    "health.replication": "单机实例没有备机,pg_stat_replication 恒为空;要取值样例得起主备",
    "memanalyze.wlm_sql": _WLM_EMPTY % "实时作业视图 gs_wlm_session_statistics",
    "memanalyze.wlm_operator": _WLM_EMPTY % "实时算子视图 gs_wlm_operator_statistics",
    "memanalyze.wlm_operator_hist": _WLM_EMPTY % "算子级历史视图 gs_wlm_operator_history(作业级 gs_wlm_session_history 有行)",
    "change.config_diff": "首末快照间没拍到参数变化(录制时在两次快照之间 ALTER SYSTEM SET 了一个参数)",
    "config.db_role_settings": "pg_db_role_setting 为空(setup.sql 里 ALTER DATABASE / ALTER ROLE ... SET 过)",
    "vacuum.autovac_workers": "录制那一刻没有 autovacuum worker 在跑(setup.sql 给 app.churn 留了一个慢清理任务)",
}

SAMPLE_CHARS = 60
RARE_TYPE_COLUMNS = 12          # 列数不超过这个的类型,逐列列出出现位置


def _esc(text: Any) -> str:
    s = "" if text is None else str(text)
    s = s.replace("\r", " ").replace("\n", "⏎").replace("|", "\\|")
    return s


def _short(text: str, n: int = SAMPLE_CHARS) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _load(out_dir: pathlib.Path, names: Sequence[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    results, missing = [], []
    for name in names:
        path = out_dir / ("%s.json" % name)
        if path.is_file():
            results.append(json.loads(path.read_text(encoding="utf-8")))
        else:
            missing.append(name)
    return results, missing


def _type_stats(results: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, int], Dict[str, Any]]:
    stats: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for res in results:
        rows = res.get("sample_rows") or []
        for col in res.get("columns") or []:
            key = (col.get("type_name") or "?", col.get("type_oid"))
            item = stats.setdefault(key, {"where": [], "py": set(), "sample": None, "values": []})
            item["where"].append("%s.%s" % (res["script"], col["name"]))
            if col.get("py_type"):
                item["py"].add(col["py_type"])
            vals = [row.get(col["name"], "") for row in rows if row.get(col["name"], "") != ""]
            item["values"].extend(vals)
            if item["sample"] is None and vals:
                item["sample"] = "%s.%s = `%s`" % (res["script"], col["name"], _short(_esc(vals[0])))
    return stats


def _type_table(stats: Mapping[Tuple[str, int], Mapping[str, Any]]) -> List[str]:
    lines = ["| type_name | type_oid | py_type | 列数 | 渲染样例(脚本.列 = 值) | 出现位置(列数少的才列) |",
             "|---|---|---|---|---|---|"]
    for (tname, oid), item in sorted(stats.items(), key=lambda kv: (-len(kv[1]["where"]), kv[0][0])):
        where = item["where"]
        lines.append("| %s | %s | %s | %d | %s | %s |" % (
            tname, oid, ", ".join(sorted(item["py"])) or "(全为 NULL)", len(where),
            item["sample"] or "(样例里无非空值)", ", ".join(where) if len(where) <= RARE_TYPE_COLUMNS else "…"))
    return lines


def _decimals(text: str) -> str:
    if "e" in text.lower() or text in ("NaN", "Infinity", "-Infinity"):
        return "科学计数 / 特殊值"
    return "%d 位" % (len(text.split(".", 1)[1]) if "." in text else 0)


def _numeric_lines(stats: Mapping[Tuple[str, int], Mapping[str, Any]]) -> List[str]:
    """numeric / float 的样例值按小数位数分布:render_cell 对它们就是 str(),小数位完全取决于 SQL 里有没有 round。"""
    lines: List[str] = []
    for (tname, _oid), item in sorted(stats.items()):
        if tname not in ("numeric", "float4", "float8") or not item["values"]:
            continue
        dist: Dict[str, List[str]] = {}
        for v in item["values"]:
            dist.setdefault(_decimals(v), []).append(v)
        parts = ["%s %d 个(如 `%s`)" % (k, len(v), _short(v[0], 30)) for k, v in sorted(dist.items(), key=lambda kv: (len(kv[0]), kv[0]))]
        lines.append("- %s:%s" % (tname, ";".join(parts)))
    return lines


def build(out_dir: pathlib.Path, names: Sequence[str], facts: Mapping[str, str]) -> str:
    results, missing = _load(out_dir, names)
    with_rows = [r for r in results if not r["error"] and r["row_count"] > 0]
    zero = [r for r in results if not r["error"] and r["row_count"] == 0]
    failed = [r for r in results if r["error"]]
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = [
        "# GRMP 回放 mock 列结构基线 —— 汇总",
        "",
        "> 只当列名 / 列序 / 列类型 / 取值格式的参照,**不当数据用**:数据来自一次性 openGauss 上临时造的负载。",
        "",
        "- 汇总时间:%s" % now,
        "- 数据库:%s" % facts.get("db_version", "?"),
        "- 执行库:appbusiness 脚本在业务库 coredb(A 兼容)执行,其余在 postgres;会话只读,语句超时 60 秒(同 executor.py)",
        "- 单元格渲染:`serialize.render_cell` + `Settings()` 默认值(布尔 t/f,NULL 渲染成空串);超过 4000 字符的样例截断并标原长",
        "- 参数取值依据:快照 %s(b=%s,e=%s,基线段 %s–%s);时间窗口 %s ~ %s;pid 等锁者 %s / 持锁者 %s / 长查询 %s;"
        "sid %s;长查询 unique_sql_id %s;节点名 %s" % (
            facts.get("snap_all"), facts.get("snap_b"), facts.get("snap_e"), facts.get("snap_base_b"),
            facts.get("snap_base_e"), facts.get("t_begin"), facts.get("t_end"), facts.get("pid_waiter"),
            facts.get("pid_holder"), facts.get("pid_longq"), facts.get("sid"), facts.get("sql_id_active"),
            facts.get("node_name")),
        "- 造数备注:%s" % (facts.get("scenario_notes") or "无"),
        "- 重录:`bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh`(只重录几条加 `--only a.b,c.d`)",
        "",
        "## 结果",
        "",
        "| 类别 | 条数 |",
        "|---|---|",
        "| 登记的脚本 | %d |" % len(names),
        "| 成功有行 | %d |" % len(with_rows),
        "| 成功 0 行 | %d |" % len(zero),
        "| 报错 | %d |" % len(failed),
    ]
    if missing:
        out.append("| 没有录制结果 | %d(%s) |" % (len(missing), ", ".join(missing)))
    out += ["", "## 成功但 0 行(只有列名与 type_oid,没有取值样例)", ""]
    if zero:
        out += ["| 脚本 | 原因 |", "|---|---|"]
        out += ["| %s | %s |" % (r["script"], _esc(REASONS.get(r["script"], "待查"))) for r in zero]
    else:
        out.append("无")
    out += ["", "## 报错(没有列结构)", ""]
    if failed:
        out += ["| 脚本 | 报错原文 | 说明 |", "|---|---|---|"]
        out += ["| %s | %s | %s |" % (r["script"], _esc(_short(r["error"], 200)), _esc(REASONS.get(r["script"], "待查")))
                for r in failed]
    else:
        out.append("无")
    stats = _type_stats(results)
    out += ["", "## 列类型一览(按列数降序;含 0 行脚本的列,它们只有 type_oid 没有样例)", ""] + _type_table(stats)
    out += ["", "## 数值列样例的小数位分布", ""] + (_numeric_lines(stats) or ["无"]) + [""]
    return "\n".join(out)
