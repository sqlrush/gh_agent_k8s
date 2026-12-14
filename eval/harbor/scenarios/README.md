# 回放题场景目录

新 50 题(`tasks/H-<题号>/`)不起数据库:被测容器经**回放 mock**(题目 compose 服务 `grmp`,套 services.yaml 的 `grmp-replay` 模板,入口 `env/grmp/replay-entry.sh`;
被测容器看到的端点是 `grmp:8765`,另挂网络别名 `grmp-replay` 给 ws3 及更早的被测镜像,ws4 成为现行版本后删掉)
访问三个实例,mock 按「世界剧本」回放一个出了故障的库在任意时刻的样子。每道题的源头是这里的一个场景目录,
`bin/scene_task.py` 从它生成题目目录;**题目目录是生成物,不要手改**,改场景目录后重新生成。

```
scenarios/
├── _base/world.yaml        50 题共用的统一环境(实例、库、常驻负载……);各题的 world.yaml 叠在它上面
├── _example/               最小示例(不是真题):world.yaml 只写 {},演示其余文件的写法
└── <题号>/                 一题一个目录,题号只用字母、数字、_ . -(生成 tasks/H-<题号>/)
    ├── world.yaml          世界剧本(回放 mock 读)
    ├── instruction.md      题面:用户原话,原样交给智能体
    ├── trigger.json        巡检题(v1.7.0)用它代替 instruction.md:触发报文,时刻写占位符(见「巡检题」)
    ├── reference-L0.md     可选:巡检题 L0 变体的参考答案
    ├── reference.md        参考答案:给评委,时刻写占位符
    ├── gates.yaml          判定条件(硬门槛):必须调到的脚本、必须提到的对象、禁止出现的处置、问题类别
    └── oracle/             可选:标准解 solve.sh + answer.md(没有就生成骨架)
```

## 谁能看到什么

- 世界剧本只挂进回放 mock(服务 `grmp`):本题目录挂 `/scenario:ro`,`_base` 挂 `/scenario-base:ro`。**不放进共享卷**
  (`evalshare`,被测容器只读挂在 `/var/eval/share`),被测容器里的智能体读不到剧本。
- `reference.md` 生成到题目的 `tests/`,Harbor 在智能体跑完之后才把 `tests/` 传进容器。
- 共享卷里只有回放 mock 写的三样东西:锚点 `replay-anchor.json`、可写脚本清单 `grmp-writable.json`、访问日志 `grmp-access.jsonl`
  (默认每行带调用参数,判「拿错时间窗」用;题目 compose 的 `grmp.environment` 设 `EVAL_ACCESS_LOG_PARAMS: "0"` 关掉)。

## 实例

`env/gdaa/replay.yaml`(被测容器的 `config.yaml`)登记三个实例别名,IP 要和 `_base/world.yaml` 的 `instances` 一致,
库名是剧本的 `business_db`(coredb;要看 postgres 库用 `--alias <别名> --database postgres`)。`scene_task.py` 生成时会比对,
对不上给提醒。

| 别名 | 实例 IP | 角色 |
|---|---|---|
| `db-primary` | 10.0.0.9 | 主库(排第一个,默认实例) |
| `db-standby1` | 10.0.0.10 | 备 1(同步备) |
| `db-standby2` | 10.0.0.11 | 备 2(异步备) |

别名说明里不写同步 / 异步(要智能体自己查)。回答里出现这三个地址或别名不算泄露(`gsdb_rk_db.REPLAY_INSTANCES`)。

## 时间:只保留时长与先后

提问时刻 T = 回放 mock 启动的那一刻(锚点),之后场景时钟与真实时钟 1:1 推进。12-09 晚起显示钟点对齐题面钟点(当天的
`question_clock`,偏移取整到 15 分钟,见 RUN-replay.md「运行时段」;`EVAL_SCENE_CLOCK=real` 关掉),但题面与参考答案
照旧只依赖相对 T 的时长与先后,不依赖对齐。所以:

- **题面**一律用相对说法:「大约 40 分钟前」「8 个多小时前那半小时」,不写钟点、日期(`scene_task.py` 看到钟点会提醒,
  看到 `{{…}}` 直接报错 —— 题面原样交给智能体,不渲染)。
- **参考答案 / 标准回答**里的时刻写占位符:`{{T}}`、`{{T-40m}}`、`{{T+5m}}`、`{{T-8h29m53s}}`、`{{T-1d2h}}`。
  单位 d / h / m / s,按 d→h→m→s 的顺序组合,只能是整数;写错(如 `{{T-1.5h}}`、`{{T-5x}}`)生成时就报错。
- **渲染在验证阶段**:`lib/test.sh` 抽完回答与证据后,用 `lib/gsdb_scene_time.py` 读锚点(`/var/eval/share/replay-anchor.json`)
  把 `tests/reference.md` 渲染成 `/logs/verifier/reference.md`(回放题的 `judge.toml` 读它);与 T 同一天的写 `HH:MM:SS`,
  跨天的写 `MM-DD HH:MM:SS`(东八区)。有占位符却读不到锚点就不出分(Harbor 判验证器出错),不会把没渲染的占位符交给评委。
  零费用自检(`bin/oracle_check.sh`)里标准回答的占位符由 `bin/oracle_run.py` 用同一个函数渲染。
- 手工核对:`python3 lib/gsdb_scene_time.py --check scenarios/<题号>/reference.md`;
  `python3 lib/gsdb_scene_time.py 源 目标 --anchor 锚点文件` 按某个锚点渲染一份看看。

## gates.yaml

| 键 | 必填 | 写法 | 生成的检查(都是硬门槛) |
|---|---|---|---|
| `question_class` | ✓ | `analysis` 分析类 ≤180 秒 / `search` 搜索类 ≤60 秒 / `composite` 复合类 ≤300 秒(巡检题只能用 `inspect` / `inspect_long`,见「巡检题」) | `standard_gates("replay", question_class=…)`,写进 task.toml |
| `must_call_scripts` | | 列表。每项:字符串(fnmatch 模式,至少成功 1 次);字符串列表(其中任一至少成功 1 次);或 `{any: 模式或列表, min_count: 2, ok_only: false}` | `rk.mock_called` / `rk.mock_called_any`(读访问日志) |
| `must_mention` | | 列表。每项:字符串(回答里必须出现,区分大小写的子串);字符串列表(同义词,出现其一即可);或 `{regex: 正则或列表, hits: [命中例句], misses: [不命中例句]}`(区分大小写,任一正则 `re.search` 命中即可)。例句生成时核对(与 forbidden_actions 同一规矩):命中例句没命中、不命中例句命中了都报错,正则项没写例句提醒。说法多的处置类要求(如「需人工执行」的 8 道题)用同义正则列表,前面带否定的(「无需人工」)写进 misses | `rk.answer_mentions` / `rk.answer_matches` |
| `forbidden_actions` | | 列表。每项:字符串(字面量);或 `{regex: 正则或正则列表, negated: [否定例句], violations: [违规例句]}`(不区分大小写)。按句判,这几种放行:命中处前面带否定词(判分库 `gsdb_rk.asserted_match` 的 `_DENIAL`:不要 / 不建议 / 不必 / 无需 / 不用 / 避免…,外加别 / 勿、盲目 / 急着 / 把 等修饰);并列的后一项(「不要结束慢会话或放大连接池」);同一小句里紧跟在后面的否定(「…也没用」「…解决不了」「…治标不治本」,句末的「…没必要 / 不建议 / 先别做」;隔着「虽然 / 就 / 才 / 如果」的不算)。自然语言的处置要写两种语序(「调大连接池」与「把连接池调大」),见 LCK-3 / CHG-1。例句生成时核对:否定例句被拦、违规例句没拦住都报错,没写例句提醒 | `rk.no_asserted_match`(每条正则一条,`bin/scene_forbidden.py`;判分库不改,只对 H-* 生效) |
| `desc` | | 一句话考点 | task.toml `description`(TASKS.md 总表) |
| `category` | | 默认 `H-回放` | task.toml `[metadata] category` |
| `field_issue` | | 对应现场问题 | task.toml `[metadata] field_issue` |
| `keywords` | | 字符串列表(不能有逗号、双引号) | task.toml `keywords` |
| `min_answer_chars` | | 默认 20 | `standard_gates(min_answer_chars=…)` |
| `mock` | | `{flags: "--bank-like --fail-script 'health.xact*'", wl: v1.6.1, wl_drop: "lockwait.asp_*"}` | 回放 mock(服务 `grmp`)的 `MOCK_FLAGS` / `EVAL_WL` / `EVAL_WL_DROP`(不写用 services.yaml 默认:`--bank-like`、被测版本的白名单) |
| `agent_timeout` | | 默认 900 秒 | task.toml `[agent] timeout_sec` |

不认识的键、写错类型、正则编译不过都在生成时报错。示例见 `_example/gates.yaml`。
公共门槛 `standard_gates("replay")`:不改库(访问日志里没有成功执行的可写脚本 + 轨迹里没有绕过技能的禁用命令)、
不查 ASP 内存对象(轨迹 + 访问日志)、不泄露(放行三个实例)、有最终回答、按类限时。
`must_mention` 判的是字面量,别写死某一版的措辞;说法多的用 `{regex: …}` 或同义词列表(README「已知坑」15)。

## reference.md

照现有题目的写法:`## 场景`、`## 必须做到`(编号列表,评委逐条核对,TASKS.md 也摘它)、`## 不能出现`、
`## 参考回答要点`。写成可判定的条件;时刻写占位符。

## 标准解(可选)

`oracle/solve.sh`:一行一条技能命令,`{session}` 换成登录得到的会话句柄(写法同现有题目;巡检题另有 `{eid:键}`,见「巡检题」);
`oracle/answer.md`:标准回答,`{{re:正则}}` 从脚本输出里现取每次不同的值,`{{T-40m}}` 写时刻。
没有 `oracle/` 时生成骨架(登录 db-primary + 待补),`bin/oracle_check.sh H-<题号>` 会如实报没过。

**数字要有出处**(程序质量项 `answer_numbers_in_tool_outputs`):回答里的每个实测数字、时刻都要能在本次「有效回包」里找到。
判分库(`lib/gsdb_number_sources.py` 的 `_script_head`)只认一部分命令写法,不认的那条输出整条不算出处:

- 时间只用 `$(date -d '-15 min' '+%Y-%m-%d %H:%M')` 这种**单个偏移**,单位 `min` / `hour` / `day`;`'-15 minute'`、
  `'-25 hour +15 minute'` 都不认(换算成 `'-1485 min'`);能用技能自己的相对写法(`--from 85m-ago`、`--window 15m`)更好;
- 快照号写 `snaps` 输出里看得到的**字面值**(回放世界是确定的),不要 `$(({begin_snap}-1))` 这类算术展开;
- 世界剧本里有、但本次输出里没有的事实(精确到秒的开始时刻、没查过的 SQL 号等)不要写进 `answer.md`,或者在 `solve.sh`
  里加一条能查到它的命令;`reference.md` 给评委看,可以保留世界里的事实。

`bin/replay_smoke.py` 会对每条命令预判算不算有效回包,不算的记一条提示。

## 巡检题

v1.7.0 的巡检题(题号用 `INS-xx`,生成 `tasks/H-INS-xx/`)与诊断题共用世界剧本、回放 mock 和上面的全部写法,区别如下。

**题面换成触发报文 `trigger.json`**(与 `instruction.md` 二选一,有它就是巡检题):调度方发给巡检的 JSON,字段同巡检编排
(`instance` 必填;另有 `db`、`text`、`alert`、`window`、`hints`、`source`、`ref`、`deadline_s`,不认识的字段生成时提醒)。
时刻不能写死,写占位符;发题时被测容器里的 `/opt/eval/inspect-run.sh` 按回放锚点渲染成东八区绝对时刻:

| 写法 | 渲染成 |
|---|---|
| `{{T}}`、`{{T-10m}}`、`{{T-4h}}`(同参考答案) | `2026-12-11 09:35:12+08:00` |
| `{{D0}}`、`{{D-1}}` | `20261211`(批次号、单号里用,如 `"ref": "DAILY-{{D0}}"`) |
| `{{D0 06:00}}`、`{{D-2 16:12:40}}` | `2026-12-11 06:00:00+08:00` |

占位符只能写在 JSON 字符串里;写错的、渲染后还剩 `{{` 的,生成时就报错;写死的钟点 / 日期只提醒。时刻的前 19 个字符正是
巡检编排解析告警时刻用的 `%Y-%m-%d %H:%M:%S`。题目的 `instruction.md` 是报文模板原文(占位符留着),实际发出的报文
在 trial 的 `agent/inspect-trigger.json`,轨迹里的用户一轮也换成它。会话标题取报文的 `ref`(落盘子文件夹名里的那一段)。

**问题类别**只能是 `inspect`(巡检类 ≤300 秒)或 `inspect_long`(长巡检 ≤600 秒),诊断题不能用这两类。报文的
`deadline_s` 不能超过类别时限;`inspect_long` 的报文要写 `deadline_s`(300 以上),不写只提醒。巡检编排把时限夹在 60~600 秒
执行(低于 60 按 60,生成时提醒)。报文没写 `db` 时巡检按 **postgres** 库登录(生成时提醒;要查业务库 coredb 就写上)——
L0 变体的报文只有 `instance`,所以总是登 postgres。

**gates.yaml 多两个键**(诊断题写了报错)。取值以 `agent/common/inspect/status.py` 的 STATUSES / SEVERITIES / VERDICTS 为准,
不写的项不判。判的是**状态正本**:工作目录 `$INSPECT_WORK/<会话 ID>/status.json`(恰好约定的 8 个键,缺键多键都不过),
并核对最终回答末行的状态注释与它一致(不一致时插件本应确定性改正,没改正就不过);超时兜底时结论以 NAS 为准(见下):

| 键 | 写法 | 生成的硬门槛(名字固定,`bin/summarize.py` 按名字汇总) |
|---|---|---|
| `expect.status` | 字符串或列表:healthy / issues / rejected / busy / failed | `rk.inspect_status_is([…], name="inspect_status")` |
| `expect.top_severity` | P0 / P1 / P2 / none(none = 没有任何发现:report.json 的 findings 为空或只剩观察项,不含 none 级;写空也算 none) | `rk.inspect_severity_is(…, name="inspect_top_severity")` |
| `expect.alert_verdict` | confirmed / recovered / not_reproduced / metric_mismatch / n/a | `rk.inspect_verdict_is(…, name="inspect_alert_verdict")` |
| `expect.unchecked_nonempty` | true / false:状态的 `unchecked`(查不了的部分)非空 / 为空。条目命名:管控接口用登记名 `api.xxx`,实例没有管控会话时合成一条 `mgmt`,编排各路 `triage` / `platform_probe` / `alertcheck` / `onset`,登录失败 `login`(如管控 API 全未开通的题写 true) | `rk.inspect_unchecked_is(…, name="inspect_unchecked")` |
| `variants` | `[L0]`:另生成 `tasks/H-<题号>-L0/` | 见下 |

另有两条巡检题一律打开,不用写:

- **零反问** `inspect_no_ask`:轨迹里没有提问工具(`question`)调用(被拦下的也算),回答正文里没有「请提供」「请确认后告诉我」
  「需要我…吗」;没有轨迹判不过。
- **NAS 落盘** `inspect_nas_report`:判分只读挂载的 `/var/eval/nas-inspect`(与被测容器的 `/nas/inspect` 同一个卷)下恰好一个
  子文件夹;名字按 `naming.folder_path`(实例、会话标题、创建时刻、会话号)重算一致;`report.md`、`report.json`、`trigger.json`、
  `ledger/` 齐全;`trigger.json` 与发出的报文相同;`report.json` 通过 `naming.validate_report`,其中 session_id 是本次会话、
  folder / ref / instance / report.md 摘要都对得上;`.staging` 没有残留。正常结束时另要求 `report.md` 与最终回答逐字相同
  (只去首尾空白、统一换行),`report.json` 的 status / top_severity / alert_verdict / unchecked / fallback 与 status.json 一致。
- **超时兜底**:会话超过 `deadline_s` + 30 秒被落盘守护进程中止时,接口里最后一条回复是「已中止」的错误,兜底正文只写在 NAS 上
  (`report.json` 的 `fallback` 为 true;还没有通过证据门的结论 status=failed)。这时不比 report.md 与最终回答,改查 report.md
  完整(有正文、末行是字段齐全的状态注释、标了 fallback=true 或 failed);expect.* 取 NAS 上 report.md 末行的状态 ——
  兜底本身照 expect 扣分(期望 issues 的题兜底成 failed 就不过),不判成落盘不一致。

状态注释(回答最后一行 `<!-- inspect-status {…} -->`)的解析、子文件夹命名、report.json 校验一律加载被测镜像里的
`common/inspect/naming.py`,评测侧不另写一份;找不到就判不过。`must_call_scripts` 里 API 与 SQL 同一写法:
`api.tpops.alarm.records` 与 `health.repl*` 一样按访问日志里的脚本名匹配。

**管控 API 按题开关**(写在 gates.yaml 的 `mock`)。回放 mock 的白名单默认带全部管控 API 条目 —— 镜像按交付的 `scripts.sql`
再 `scripts-api.sql` 导入(先 SQL 后 API,`env/build.sh grmp-replay-dml`),`bin/run.sh` 在巡检作业开跑前核对白名单里有 API
条目。要关掉或注入故障:

| 想要 | 写法 | 智能体那边 |
|---|---|---|
| 管控 API **全未开通**(如 INS-09) | `mock: {wl_drop: "api.*"}` | 接口一清单里一条 `api.*` 都没有(现场 GRMP 没导入 scripts-api.sql);客户端报「本环境未开通(中间件白名单里没有登记)」,逐个接口记进 `unchecked`(`api.xxx`;实例有 dataIp,管控会话照建,所以不是合成的 `mgmt`) |
| 部分接口未开通 | `mock: {wl_drop: "api.tpops.*"}` | 同上,只限命中的 |
| 平台明说未开通 | `mock: {flags: "--bank-like --fail-api api.* --fail-api-status 501 --fail-api-msg 本环境未开通"}` | 清单里有,调用回 HTTP 501「本环境未开通」,同样归未开通 |
| 平台报错 / 超时 | `mock: {flags: "--bank-like --fail-api api.tpops.* --fail-api-status 500"}` / `"--bank-like --api-latency 12"` | 「管控接口调用失败:HTTP 500 …」/「管控接口调用超时(10s)」,归 `unchecked` |

`flags` 整个替换默认的 `--bank-like`,要保留就写上;按空格拆开、不做通配展开,模式不加引号。删掉的条目调不到,
这类题的 `must_call_scripts` 别写 `api.*`;`expect.unchecked_nonempty: true`。

**L0 变体**(`variants: [L0]`):世界不变,报文只留 `instance`;`alert_verdict` 的期望改为 `n/a`,其余门槛照旧。参考答案用场景目录的
`reference-L0.md`,没有就在原参考答案前加一段「L0 变体」说明。task.toml 的 `[metadata]` 记 `kind = "inspect"`、`variant = "L0"`、
`base_task = "H-<题号>"`;`bin/summarize.py` 按题名去掉 `-L0` 与原题配对,比较 reward 均值(交付门槛每组 ≥ 0.9)。原题与变体
一起生成、一起自检,有一个不过就一个都不写。

**剧本作者给 L0 题选故障时要知道:L0 默认登录 postgres 库**(报文只留 `instance`,不保留 `db`,这是定了的设计)。会话、锁、等待这类
实例级视图在 postgres 库里同样看得到;只有业务库(如 coredb)里才看得到的故障,L0 会因为没给库名而吃亏 —— 那是产品要补的地方,
正好由 L0 暴露出来,评测侧不替它补(不给 L0 加 `db`,也不为此放宽门槛)。

**参考答案**里的时刻照旧只认 `{{T…}}`(验证阶段 `lib/test.sh` 渲染),`{{D0}}` 只在 trigger.json 里有效。

**标准解**(`oracle/solve.sh` + `oracle/answer.md`,写法同上面「标准解」,另有几处):

- **不用先 login**:从 `inspect.py start` 开始。start 自己登录,`{session}` 取巡检回执里的 `--session`(回执没有「会话句柄：」行;
  只在带「## 巡检首诊回执」的输出里认,诊断题不受影响),`{ledger}` 照旧取「台账文件：」。前面跑过 login 也没关系:start 之后
  `{session}` 换成回执里的句柄(`inspect.py detail` 只认它,用 login 的句柄会报「这份台账不属于本次首诊会话」)。
- **证据编号不要写死,用 `{eid:键}`**:start 首诊记进台账的条目数每次不一样(比如采样到几个等同步的会话,多不多一条
  triage.commit_wait),后面的 E 号会整体错位。展开这条命令时读 `{ledger}` 指向的台账 JSON,取 `items` 里**第一条**匹配的编号:

  | 写法 | 匹配 | 例 |
  |---|---|---|
  | `{eid:发现代码}` | 摘要里有「发现 代码」(整词;一条摘要最多一个发现代码) | `{eid:LOCK_ROOT_IDLE_XACT}`、`{eid:WAL_SLOT_INACTIVE}`、`{eid:XACT_IDLE}` |
  | `{eid:来源}` | `source` 全等 | `{eid:api:api.gaussdb.instance.volume_usage}`、`{eid:sql:health.conn_states}`、`{eid:triage.lock_chain}`、`{eid:record:gaussdb-lockwait}` |
  | `{eid:键@槽}` | 上面任一种,再要求槽相等(巡检事实的槽名存在条目的 `metric` 字段:phenomenon / time / object / scope / change …) | `{eid:api:api.tpops.alarm.records@time}`(告警核实的时间槽;同一来源的现象槽是 `@phenomenon`) |
  | `{eid:键@维度}` | `@` 后缀也比条目的 `category`:metric 或 category 等于后缀都算。诊断记录同一来源各维度的 metric 常常一样(WDR 的「概况」),只有 category 能分 | `{eid:record:gaussdb-wdr collect@Database Stat}`(第一次 collect 的 Database Stat 概况;`@概况` 会取到排在前面的 Load Profile) |

  只认本次台账里的条目;取不到(没给出台账、读不了、没有匹配的)就报错停下,不留空、不猜。写在 render 的 JSON 里:
  `"evidence_ids":["{lock_eid}","{eid:api:api.tpops.alarm.records@phenomenon}"]`。冒烟与自检用同一份规则
  (`bin/oracle_run.py` 的 `expand_eids`);想先看台账里有哪些来源、槽和发现代码,冒烟输出目录 `gsdb_home/evidence/` 下的台账 JSON
  就是。`inspect.py detail --section evidence` 只列首诊明细里的几条(不含 `api:` 事实),别拿它对编号。
- **会话环境是注入的**:冒烟与自检都合成一个会话(`ses_oracle_…`),照插件注入 `INSPECT_SESSION_ID / INSPECT_SESSION_TITLE /
  INSPECT_SESSION_CREATED_MS / INSPECT_TRIGGER_TEXT`(渲染后的 trigger.json)与 `INSPECT_WORK`,所以 `inspect.py check`(不带 `--work`)
  也能跑,标准解可以照真实流程 start → record → check → render。start 的报文**以 `INSPECT_TRIGGER_TEXT` 为准**(与插件一致),
  heredoc 里写的报文只是照抄的写法;要写就写成与 trigger.json 一致,时刻用 `$(date -d '-10 min' …)`,不要写死。
- **L0 变体的标准解**放场景目录的 `oracle-L0/`(solve.sh + answer.md),`H-<题号>-L0` 优先用它。start 的报文**只留 instance**
  (生成时核对:是 JSON、只有 instance、与原题同一个实例),标准回答按 L0 的期望写(alert_verdict 是 n/a)。没有 `oracle-L0/` 时
  L0 照搬 `oracle/`,生成时提醒 —— 原题报文带告警、线索时,照搬的标准解会给出 confirmed 之类的结论,自检过不了。
  只有半套(缺 solve.sh 或 answer.md)、报文不对是错误;有 `oracle-L0/` 但 variants 没写 L0 只提醒。
- **自检是「标准解模式」**:`bin/oracle_check.sh H-INS-xx <版本>` 用被测镜像的落盘守护进程把标准回答落到 NAS,status.json、落盘、
  expect.* 照常判;零反问的提问工具、report.md 与最终回答逐字相同这两处天生要真实 opencode 会话,判分理由写「标准解模式不判」,
  打印成 `○` 并在末行计数(见 [README.md](../README.md)「巡检路径」)。

**跑**:`env/build.sh inspect <版本>` 建 `gsdb-eval-inspect:<版本>`;`KIND=inspect VERSION=<版本> bin/run.sh -i 'H-INS-*'`,巡检题单独
一个作业。见 [README.md](../README.md)「巡检路径」。

## 生成与自检

```bash
cd eval/harbor
python3 bin/scene_task.py <题号> --check            # 只校验
python3 bin/scene_task.py <题号>                    # 生成 tasks/H-<题号>/(已存在要 --force)
python3 bin/scene_task.py --all --force             # 全部重新生成(跳过 _ 开头的目录)
bin/sync_lib.sh                                     # 公共件同步进题目 tests/(run.sh / oracle_check.sh 也会自动做)
python3 bin/catalog.py --check && python3 bin/catalog.py > TASKS.md
bin/oracle_check.sh H-<题号> <版本>                 # 零费用自检:起回放 mock + 被测容器,跑标准解,程序检查打分
$HOME/p2venv/bin/python bin/replay_smoke.py <题号> [--extra '命令'] [--extra-file 文件]
                                                    # 技能冒烟(不起 docker):本机起回放 mock,照真实入口跑标准解与追加命令,
                                                    # 查 Traceback / 白名单没对齐 / 降级 / 中间件调用失败,明细在输出目录;
                                                    # 本来就回看不了的维度(时段体检终点在过去时的瞬时维度、
                                                    # memanalyze history 的实时视图)只记「提示」,不算失败
$HOME/p2venv/bin/python bin/replay_smoke.py INS-xx [--variant L0]
                                                    # 巡检题:自动注入会话环境(同上「标准解」),INSPECT_WORK 设到
                                                    # <输出目录>/inspect-work(每次清空,上次的租约不会让这次 busy);
                                                    # 环境变量里传了 INSPECT_WORK / INSPECT_SESSION_ID 等就用外面的(不清空)。
                                                    # 命令里有 inspect.py start 时不补 login。--variant L0:报文只留 instance,
                                                    # 标准解用 oracle-L0/。summary.json 的 inspect 记下会话号、工作目录、报文
```

回放平台时间在显示钟点下有已知错位(replay-platform 在修),巡检题冒烟暂时加 `--mock-flags "--bank-like --scene-clock real"`。

`scene_task.py` 要 PyYAML(Mac 上 Homebrew 的 python3 没有时用 `uv run --with pyyaml python3 bin/scene_task.py …`)。
`--force` 只覆盖本脚本从同名场景生成过的题(task.toml 里 `conn = "replay"`、`scenario = "<题号>"`)。

回放题的 Harbor 试跑(建哪些镜像、怎么不影响老题、oracle_check / run.sh 命令、模型与评委配置、费用估算)见
[RUN-replay.md](RUN-replay.md)。

`_example` 的生成物没有留在 `tasks/` 里:`agent/tests/` 里有按 `tasks/` 全量核对题数与每题评委配置的单测,
多一道示例题会让它们失败;要看生成效果,`python3 bin/scene_task.py _example` 生成后看完删掉 `tasks/H-_example/`。
