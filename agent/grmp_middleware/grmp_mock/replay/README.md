# GRMP 回放后端(Harbor 新 50 题)

Harbor 评测里不起数据库:被测模型调技能,技能调 GRMP,GRMP 按「世界剧本」回放一个出了故障的库在调用那一刻的样子。
协议、鉴权、白名单、信封、访问日志全部复用 `grmp_mock`,只换执行后端(`server.App._execute` 是唯一接缝)。

```
world.yaml(_base 统一环境 + 本题)──编译一次──▶ WorldModel
                                                 │  每次调用
GRMP 请求 ─▶ server.App ─▶ ReplayBackend.execute ─▶ State(实例, 场景时刻 t, 库) ─▶ projectors[脚本名](state, 参数)
                            (route / render 校验 / 列核对 / formatting / serialize 与真后端同一套)
```

## 时间

- 提问时刻 T = mock 启动的真实时刻(锚点写进 `--anchor-file`);之后按真实时钟 1:1 推进。
- **不对齐剧本里的绝对钟点,只保留时长与先后**。数据库时间就是真实的东八区时间。
- 场景时刻 t 是相对 T 的秒数(T 之前为负)。投影器里一律 `st.local(t)` 转本地时间,`st.now` 是此刻;不要用 `datetime.now()`。
- 世界文件里的时刻:`T-40m`、`T+5m`,或按剧本钟点写 `D0 09:20:05`、`D-1 20:00:03`(本题给 `question_clock`)。
- 统一环境有昼夜系数(`diurnal`:白天 08–20 点为 1,夜里约 0.14),业务 SQL 速率随场景钟点变化。
- WDR 快照落在剧本钟点的整点(+2 秒)上;计数器过一层时间扭曲(`noise.warp`),整点窗口增量与剧本一致、短时增速有起伏、只增不减。

## 目录

| 文件 | 内容 |
|---|---|
| `timespec.py` `clock.py` `noise.py` `series.py` | 时刻写法、场景时钟、确定性随机(尾数、拆分、扭曲)、曲线与积分 |
| `world.py` | 世界文件载入与叠加(实体列表按 name/id 合并;`key+:` 追加) |
| `model/catalog.py` | 库、表、索引、分区、列 |
| `model/load.py` | SQL 负载:分段速率 × 单次耗时拆分 → 累计计数器、并发 |
| `model/pools.py` `actors.py` `activity.py` | 连接池连接、明确会话 / 人群 / 定时作业 / 后台线程、某一刻的全部会话 |
| `model/locks.py` | 锁表、冲突、队列、谁挡谁(block_sessionid 与 pg_blocking_pids 两种口径) |
| `model/history.py` | gs_asp 样本时刻、语句执行历史、WDR 快照 |
| `model/instance.py` | CPU、内存账、事务号、WAL 位置与复制、后台写、库级计数器 |
| `model/health_repl.py` `model/archive.py` | 复制拓扑与复制槽(含 `instances[].down_at` 的断开、`replication_slots`)、归档进度与归档失败(`archive`);写法见 PLATFORM.md §4 |
| `model/env_host.py` `model/host_extra.py` | 主机运行态(`env.os_runtime`)与库外负荷(`platform.metrics.host_extra`、每晚备份),平台主机曲线同源 |
| `identity.py` | 版本、系统标识、参数现值与变更、GRMP 自己的账号 |
| `model/platform_ids.py` | 管控平台侧的项目、实例、节点 ID(按世界种子确定性生成) |
| `state.py` | `WorldModel` 与 `State`(投影器唯一的数据入口) |
| `formatting.py` | 按列类型(基线录像)渲染取值 |
| `backend.py` | 回放执行后端 |
| `projectors/` | 每条白名单脚本一个投影器(按家族分文件);`projectors/api_*.py` 是管控 API 的投影器 |
| `run.py` | 开发用:在场景时刻直接跑一条脚本(或一个 `api.` 开头的管控 API)看结果 |
| `check.py` `check_params.py` | 一致性检查:T、T+90s、T+300s 在三个实例上把有投影器的脚本各跑一遍,核对报文、时间、身份、锁、单调 |
| `check_world.py` | 一致性检查 · 库内新能力:不可达、复制槽、归档进度、分钟级走势(asp_* / stmt_hist_series) |
| `check_api.py` `check_api_facts.py` | 一致性检查 · 管控 API 与库内同一事实 |
| `baseline/` | 基线录像:真库上每条脚本的列名、列类型、取值样例(只当格式参照) |

## State 常用接口(投影器只用这些;缺什么在自己家族的模块里组合,不改核心)

- 时间:`st.t`、`st.now`、`st.local(t)`、`st.scene_of(本地时间)`、`st.instance_start`、`st.stats_reset`
- 实例:`st.inst`(name / data_ip / node_name / is_standby / sync)、`st.is_standby`、`st.im`(InstanceModel)、`st.db`(本次连的库)
- 会话:`st.sessions`(此刻全部会话,含 GRMP 自己 `st.self_view`)、`st.sessions_at(t)`(任一时刻全部会话)、
  `st.active_sessions_at(t)`(采样口径,只活跃)、`st.session_by_pid(pid)`;`SessionView` 字段见 `model/session_types.py`;
  家族模块补会话(如自动清理 worker)登记到 `state.SESSION_SOURCES`
- 锁:`st.locks`(LockGraph:`rows`、`waiting()`、`holders(target)`、`blocker(row)`、`blockers_all(row)`、
  `same_lock_holders(row)`、`root_of(row)`、`blocked_count(key)`)、`st.lock_graph_at(t)`(历史采样时刻)
- SQL:`st.sqls`、`st.sql_by_id(id)`、`st.sql_cum(sql, key[, t])`(自实例启动;含执行完的明确会话步骤与作业运行)、`st.sql_window(sql, key, a, b)`、`st.db_cum(key[, db, t])`(自统计重置)、
  `st.executions(origin, t)`(逐次执行完的语句)、`st.cpu_busy_cores(t)`;key 是 `calls` 或单次字段(`ms cpu_ms io_ms wal_ms lock_ms lwlock_ms sync_ms net_ms blks_read blks_hit rows tup_* wal_bytes mem_mb commits ...`)
- 库级与后台写:`st.db_stat(db[, t])`(pg_stat_database 一行)、`st.bgwriter([t])`(pg_stat_bgwriter 一行)
- 等待与时间模型:`st.wait_totals([t])`(次数只增不减)、`st.time_model([t])`
- 历史:`st.asp_times(a, b)`(落表样本时刻)、`st.statement_history(a, b)`、`st.snapshots()`、`st.snapshot(id)`、`st.retention`
- 表统计:`st.table_stat(表, t)`(`model/tablestats.py`:n_live_tup / n_dead_tup / n_mod_since_analyze / last_* / *_count / reltuples / relpages / counters,各家族统一用它)
- 对象:`st.model.catalog`(`database(name)`、`table(name)`、`tables_in(db)`、`index(name)`)
- 参数与身份:`st.param(name)`、`st.params()`(按当前实例:`instances[].params` 可写某台与全局不同的参数)、`st.model.identity`(version、kernel、system_identifier、grmp_user …、`overrides_at(t)`)
- 实例级:`st.im.primary_lsn(t)`、`standby_lsn(node, stage, t)`、`standby_lag(...)`、`rollback/deadlocks/temp_files/xid.value(t)`、
  `mem(key, 默认)` / `memory`(按当前实例:`instances[].memory` 逐键叠在全局 `memory` 上,写法同 `instances[].params`)、
  `gauge(key, 默认, t)`、`bg_counter(key, 默认速率).value(t)`、`checkpoints_timed(t)`
- 工具:`projectors/_util.py`(参数取值 `p_int/p_str/p_time`、`db_oid`、`rel_oid`、`locktag`、`activity_row`)

## 投影器约定

1. `@projector("家族.名")`,返回 `list[dict]`;键 = 本版脚本最外层 SELECT 的列名(backend 会核对并告警)。
   认不出列的脚本(WITH / EXPLAIN 开头)按 `baseline/<脚本名>.json` 的列。
2. 值给 Python 原生值:数、`datetime`(本地时间)、`timedelta`、布尔、dict;**不要自己格式化成字符串**
   (小数位、时间写法、t/f 由 formatting 按列类型统一处理)。SQL 里写成 `CASE … THEN 1 ELSE 0` 的列给 1/0。
3. 一切数字从 State 推出来,不在投影器里写死某道题的事实。剧本没写的东西给「正常运转的库」该有的样子,
   而不是空的:模型去查与本题无关的方面,看到的应该是正常数据。
4. 同一事实处处一致:会话、锁、SQL、对象、参数在各脚本里属性相同;总数 = 分项之和;累计值单调;窗口增量 = 两次累计之差。
5. 确定性:同一脚本、同一参数、同一时刻结果完全一样(随机只用 `noise`,种子带上对象和时间桶)。
6. 结果、报错、应用名、SQL 文本里不能出现 mock、scenario、test、demo、剧本、题号、故障这类字样。
7. 备库(`st.is_standby`):写入类计数器为 0、`pg_is_in_recovery()` 为真;读 statement_history 的脚本 backend 已统一回 400。

## 管控 API(v1.7.0)

白名单里 `script_type = API` 的条目(登记见 `scripts/registry/api/`,过程见 `grmp_middleware/README.md`「管控 API 条目」)
在回放里由 API 投影器回平台的原始响应体。协议、参数校验、时间窗、拼请求、失败注入、超时、keep / drop 过滤都在 mock 那一层
(`api_invoke.ApiInvoker`),回放只负责「平台此刻会回什么」:`server.App` → `ApiInvoker` → `ReplayBackend.execute_api`
→ `API_PROJECTORS[登记名](state, typed, request)`。

### 投影器约定

1. 写在 `projectors/api_<域>.py`(文件名以 `api_` 开头),模块导出一张表
   `API_PROJECTORS = {"api.<gaussdb|tpops>.<域>.<名>": 函数}`;`load_all_api()` 自动收集本包下全部 `api_*.py`。
   模块没导出这张表、或同一个接口在两个模块里都登记了,载入时直接报错。不用 `@projector`(那是 SQL 脚本的表)。
2. 函数签名 `fn(state, typed, request) -> 响应体`:`state` 同 SQL 投影器(连的库固定为 postgres,实例按 GRMP 的 dataIp);
   `typed` 是 `parse_values` 之后的取值(INTEGER 为 int、EPOCH_MS 为 int、STRING_LIST 为 list …,登记里不是必填的没传就没有这个键);
   `request` 是 `build_request` 拼好的 `PlatformRequest(method, path, query, body)`,`query` 里 STRING_LIST 是列表。
   两个都只读,不要改。
3. 返回平台**完整**的原始响应体:dict,或者产品文档里顶层就是数组的接口直接返回 list。字段照产品文档(API 参考)的
   响应示例造,可以比登记的 keep 多,过滤由 mock 统一做;敏感字段(password、token 等)不用自己删,`filter_response` 会删。
   值用原生 JSON 类型(数、布尔、嵌套对象),时间按文档的写法(毫秒数或时间串)给,不要套 SQL 那套 formatting。
4. 平台该报错的地方抛 `api_platform.ApiPlatformError(状态码, error_code, error_msg)`,取值不合法(如 limit 越界、
   单独一个 `*`)用 `api_platform.param_error(说明)`(400 + `DBS.280001`);投影器自身的程序错误 mock 回 500 并把 traceback
   打到 stderr。**不要回空结果**来表示「不支持」:空结果会被读成「平台上什么都没有」。
5. 同一事实处处一致:实例、节点、IP、版本、规格从 `state` 和 `platform_ids.ids_for(state.model)` 推,与 SQL 脚本看到的库是
   同一个;确定性与禁用字样同 SQL 投影器的第 5、6 条。
6. **没有投影器的接口**:回放统一回 `HTTP 501 NotImplemented 本环境未开通该接口`(调用方看到的 msg 是
   `管控接口调用失败:HTTP 501 NotImplemented 本环境未开通该接口`),stderr 打一行 `[REPLAY]`。客户端把它记成「本环境未开通」,
   不是故障。
7. 回放给每次调用加 0.3–0.8 秒的自然时延(按接口名和场景秒数确定),计入 mock 的超时判断。

现有:`api_instance.py`(`api.gaussdb.instance.list`、`api.tpops.instance.list`)。世界里的三台实例(主库加两台备库)在平台上
是**同一个**集中式实例的三个节点:实例列表回一个实例、三个 nodes(主节点在前,`name` 是文档风格的平台节点名:GaussDB `<实例名>_gaussdbv5dn1_0` …、TPOPS `<实例名>_root_0` …(与 hostname 相同),库内仍是 dn_6001 …,
`data_ip` / `private_ip` 都等于 GRMP 的 dataIp);实例级 `private_ips` 是单元素数组 `"a / b / c"`。
id / name 精确匹配,以 `*` 开头时模糊匹配;offset ≥ 0,limit 1–100。

### 平台 ID(`platform.ids`)

```yaml
platform:
  ids:
    seed: core-2026                                   # 种子;不写用 identity.system_identifier
    project_id: 0a1b2c3d4e5f60718293a4b5c6d7e8f9      # 可写死(32 位小写十六进制);mock 的 --project-id 优先
    instance_id: auto                                 # auto(默认)按种子生成,或写死 <32 位十六进制>in14
    instance_name: gauss-9e88                         # 不写按种子生成 gauss-<4 位十六进制>
```

- 形态照 API 参考的响应示例:项目 = 32 位十六进制,实例 = 32 位十六进制 + `in14`,节点 = 32 位十六进制 + `no14`;
  节点 ID 由种子和节点名确定。
- 都不写时全部由种子生成,同一世界每次回放都一样。注意各题共用 `_base` 的 system_identifier,题里不写 `seed` 的话,
  这些题的平台 ID 也相同;要区分就在本题 `world.yaml` 里写 `platform.ids.seed`。
- 写死的值格式不对时,世界载入报 `WorldError`。投影器里一律用 `platform_ids.ids_for(state.model)` 取,不要自己算。
- `platform` 一节的其余部分(主机状态、告警、任务、备份、巡检记录 …)由 `model/platform_spec.py` 解析,写法见该模块说明;
  ids 的取值只由 `platform_ids` 生成。
- 连真库(不是回放)时没有世界,项目 ID 用固定种子 `grmp-sql-backend` 生成。

## 世界文件

统一环境 `eval/harbor/scenarios/_base/`:`world.yaml` 先读,同目录其余 `*.yaml` 按文件名顺序叠上去(各家族的默认数据各放一份,
如 `_base/memory.yaml`)。各题 `eval/harbor/scenarios/<题号>/world.yaml` 叠在最上面。各节写法见对应模型文件的模块说明。

- 长尾 SQL(`tail` 一节,`model/tail.py`):统一环境除了点名的十几条,再按表和列生成 400 条业务 SQL 承担其余负载
  (每条每小时不超过 900 秒;快查询 / 增删改 / 范围与汇总三组,行锁等待落在增删改组)。生成的 SQL 带 `extra["tail"]`,
  编号由种子决定,测试里不要写死。各题一般不用动它。
- 拼字面量的应用(`sql_forms` 一节,`model/sql_forms.py`):把值拼进 SQL 文本、不用绑定变量的应用,一个模板按种子展开成
  N 条普通 SQL(去掉常量后各不相同,编号按归一后的正文求;合计速率按权重分摊),在 Top SQL 里散成很多条小的。
- 解析 / 计划 / 重写耗时(`model/aggregates.py` 的时间模型):SQL 分段写了 `parse_ms` / `plan_ms` / `rewrite_ms` 的,
  那部分执行的 PARSE / PLAN / REWRITE_TIME 按显式值记;其余仍按固定比例拆,比例可用 `time_model: {shares: {...}}` 覆盖。
- 停跑(`quiesce` 一节,`model/load.py`):表被排队的强锁挡住期间,碰这张表的 SQL(点名的和长尾的)一律停跑,
  由剧本里的排队会话代表卡住的请求。锁风暴类的题必须写,否则长尾会话会在强锁排队后还拿到弱锁。
- `sqls[].tables` 里的表必须在 `tables` 一节里有(表名 schema.表 与剧本一致)。
- 统计重置默认晚于实例启动 3 秒;表的自动清理 / 收集只写最近几次时,更早的按每天同一钟点往前推。

## 开发

```bash
cd agent
python3 -m grmp_middleware.grmp_mock.replay.run --world ../eval/harbor/scenarios/LCK-3 \
    --base ../eval/harbor/scenarios/_base --script lockwait.pairs --param limit=5 --at T+10s
```
管控 API 用同一个命令,`--script` 写登记名(走正式登记,与 mock 接口二同一套校验和过滤):
```bash
python3 -m grmp_middleware.grmp_mock.replay.run --world ../eval/harbor/scenarios/LCK-3 \
    --base ../eval/harbor/scenarios/_base --script api.gaussdb.instance.list --param limit=10 --at T+10s
```
每题写完后跑一致性检查(有发现退出码 1;`--show-errors` 列出真库同样会报的错):
```bash
python3 -m grmp_middleware.grmp_mock.replay.check --world ../eval/harbor/scenarios/LCK-3 --base ../eval/harbor/scenarios/_base
```
单测放 `agent/tests/test_grmp_replay_*_units.py`(管控 API 的放 `test_grmp_replay_api_units.py`);来宾机没有 pytest,在 Mac 上用 `PATH=$HOME/p2venv/bin:$PATH python -m pytest`。
