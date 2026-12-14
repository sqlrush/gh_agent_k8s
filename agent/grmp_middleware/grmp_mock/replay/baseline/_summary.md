# GRMP 回放 mock 列结构基线 —— 汇总

> 只当列名 / 列序 / 列类型 / 取值格式的参照,**不当数据用**:数据来自一次性 openGauss 上临时造的负载。

- 汇总时间:2026-12-08 11:30:30
- 数据库:(openGauss-lite 5.0.3 build 89d144c2) compiled at 2024-07-31 21:39:16 commit 0 last mr  release
- 执行库:appbusiness 脚本在业务库 coredb(A 兼容)执行,其余在 postgres;会话只读,语句超时 60 秒(同 executor.py)
- 单元格渲染:`serialize.render_cell` + `Settings()` 默认值(布尔 t/f,NULL 渲染成空串);超过 4000 字符的样例截断并标原长
- 参数取值依据:快照 1,2,3,4,5(b=4,e=5,基线段 3–4);时间窗口 2026-12-08 10:30:29 ~ 2026-12-08 11:40:29;pid 等锁者 281470501181088 / 持锁者 281468702873248 / 长查询 281470450849440;sid 3795808743;长查询 unique_sql_id 3477695539;节点名 gaussdb
- 造数备注:无
- 重录:`bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh`(只重录几条加 `--only a.b,c.d`)

## 结果

| 类别 | 条数 |
|---|---|
| 登记的脚本 | 159 |
| 成功有行 | 148 |
| 成功 0 行 | 4 |
| 报错 | 7 |

## 成功但 0 行(只有列名与 type_oid,没有取值样例)

| 脚本 | 原因 |
|---|---|
| health.replication | 单机实例没有备机,pg_stat_replication 恒为空;要取值样例得起主备 |
| memanalyze.wlm_operator | openGauss-lite 单机内核不填实时算子视图 gs_wlm_operator_statistics:前置参数全开(enable_resource_track / use_workload_manager / resource_track_level=operator / resource_track_cost=10)、长查询正在跑也是 0 行;og5 上同样(见 skills/gaussdb-memanalyze/scripts/wlm.py) |
| memanalyze.wlm_operator_hist | openGauss-lite 单机内核不填算子级历史视图 gs_wlm_operator_history(作业级 gs_wlm_session_history 有行):前置参数全开(enable_resource_track / use_workload_manager / resource_track_level=operator / resource_track_cost=10)、长查询正在跑也是 0 行;og5 上同样(见 skills/gaussdb-memanalyze/scripts/wlm.py) |
| memanalyze.wlm_sql | openGauss-lite 单机内核不填实时作业视图 gs_wlm_session_statistics:前置参数全开(enable_resource_track / use_workload_manager / resource_track_level=operator / resource_track_cost=10)、长查询正在跑也是 0 行;og5 上同样(见 skills/gaussdb-memanalyze/scripts/wlm.py) |

## 报错(没有列结构)

| 脚本 | 报错原文 | 说明 |
|---|---|---|
| explain.runtime_plan | ERROR: function gs_get_explain(bigint) does not exist (SQLSTATE 42883) | openGauss 5.0.3 没有函数 gs_get_explain(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| explain.runtime_plan_int4 | ERROR: function gs_get_explain(integer) does not exist (SQLSTATE 42883) | openGauss 5.0.3 没有函数 gs_get_explain(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| health.xlog_by_session | ERROR: column "xlog_quantity" does not exist (SQLSTATE 42703) | openGauss 5.0.3 没有 pg_stat_activity.xlog_quantity 列(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| memanalyze.sql_mem_history | ERROR: column "used_memory" does not exist (SQLSTATE 42703) | openGauss 5.0.3 没有 statement_history.used_memory 列(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| procinfo.source_adm | ERROR: relation "pg_catalog.adm_source" does not exist on gaussdb (SQLSTATE 42P01) | openGauss 5.0.3 没有视图 ADM_SOURCE(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| proctune.source_adm | ERROR: relation "pg_catalog.adm_source" does not exist on gaussdb (SQLSTATE 42P01) | openGauss 5.0.3 没有视图 ADM_SOURCE(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |
| vacuum.kernel_info | ERROR: function gs_get_kernel_info() does not exist (SQLSTATE 42883) | openGauss 5.0.3 没有函数 gs_get_kernel_info()(GaussDB 私有,脚本注释里有写);本环境录不到列结构,要在 GaussDB 上补录 |

## 列类型一览(按列数降序;含 0 行脚本的列,它们只有 type_oid 没有样例)

| type_name | type_oid | py_type | 列数 | 渲染样例(脚本.列 = 值) | 出现位置(列数少的才列) |
|---|---|---|---|---|---|
| text | 25 | str | 400 | change.config_diff.param_name = `autovacuum_vacuum_cost_delay` | … |
| int8 | 20 | int | 188 | change.recent_stats.total_bytes = `1761280` | … |
| numeric | 1700 | Decimal | 117 | diag.asp_app_series.avg_active = `0.12` | … |
| int4 | 23 | int | 49 | change.recent_ddl.is_primary = `0` | … |
| name | 19 | str | 29 | explain.from_history.schema_name = `"$user",public` | … |
| float8 | 701 | float | 19 | health.long_xact.xact_age_s = `32.477667` | … |
| float4 | 700 | float | 6 | proctune.column_stats.n_distinct = `-1.0` | proctune.column_stats.n_distinct, proctune.column_stats.null_frac, proctune.column_stats.correlation, sqltune.column_stats.n_distinct, sqltune.column_stats.null_frac, sqltune.column_stats.correlation |
| bool | 16 | bool | 5 | health.long_xact.waiting = `f` | health.long_xact.waiting, health.overview.in_recovery, vacuum.xmin_holder.is_oldest, vacuum.xmin_holder.background, wdr.table_writes.is_toast |
| timestamptz | 1184 | datetime | 4 | explain.active_pid.query_start = `2026-12-08 11:29:58.526730+08:00` | explain.active_pid.query_start, explain.session_by_pid.query_start, memanalyze.wlm_sql.start_time, memanalyze.wlm_sql_hist.start_time |
| json | 114 | list | 1 | sqltune.plan_json.QUERY PLAN = `[{"Plan": {"Node Type": "Limit", "Startup Cost": 158.35, "To…` | sqltune.plan_json.QUERY PLAN |

## 数值列样例的小数位分布

- float4:1 位 14 个(如 `-1.0`);6 位 4 个(如 `0.335634`)
- float8:1 位 24 个(如 `0.0`);5 位 1 个(如 `31.46428`);6 位 14 个(如 `32.477667`)
- numeric:0 位 148 个(如 `1943003`);1 位 16 个(如 `1.8`);2 位 94 个(如 `0.12`);3 位 3 个(如 `1.843`);16 位 4 个(如 `45.3359375000000000`);20 位 2 个(如 `0.51562500000000000000`)
