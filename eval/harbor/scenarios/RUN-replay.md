# 回放题(H-*)Harbor 试跑清单

在 Mac 上跑(`cd ~/gh_agent_k8s-161/eval/harbor`,`export PATH=$HOME/.orbstack/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH`)。
**被测版本(2026-12-08 用户拍板)**:1.6.0 产品镜像 + 评测层叠上工作区 1.6.1 的技能和插件,不走发布流水线、不提交。
**当前口径(12-09 13:14 起)**:`gsdb-eval-runtime:v1.6.1-ws4`(151217ff4897,当时工作区全量单测 8640 过、0 失败后建)配
`gsdb-eval-grmp:replay-v1.6.1-r5`(35acb6283f6c,含 EVAL 列检查),作业名 `h-<题号>-v161ws4-k1`,见第 4 节「回归记录」。
此前是 `v1.6.1-ws3`(12-09 00:01 建,07:15 原样重建)配 `replay-v1.6.1-r4`,两者与 pin 容器都保留。
**12-09 凌晨镜像被 kubelet 回收、07:15 原样重建,镜像 ID 变了**(见下节「镜像被回收与重建」)。
**评委(12-08 晚用户定)**:从这一轮起换成 DeepSeek 的 `deepseek-v4-pro`(OpenAI 兼容接口,经本作业的模型凭据代理,
run.sh 加 `EVAL_JUDGE_VIA_PROXY=1`,见第 5 节),**分数不能和 Gemini(`gemini-4-neon`)评的轮次直接比**。
第 2、3 步零费用(只建镜像、起容器);第 4 步 run.sh 花钱:12-08 晚 K=1 试跑只跑了 2 题就因 Gemini 评委 401 停下,
LCK-3 还撞上 render 输出超限;SQL-3 已用新评委补评(见第 4 节「试跑记录」)。
**12-09 起换 `v1.6.1-ws3` + `replay-v1.6.1-r4`,分两批跑**(见「运行时段」):题面只有相对说法的 7 题随时可跑,
CON-1 / PRC-1 / SQL-3 只在上午约 09:30 以后跑。

## 本机现状(2026-12-09 07:20 更新)

| 项 | 现状 |
|---|---|
| 被测镜像 | **`gsdb-eval-runtime:v1.6.1-ws3`**(现为 a91a95580a09,1.27GB,12-09 07:15 重建;00:01 原建的是 9f4a76ddb57f,第一批 7 题用的是原建那份)= `gsdb-eval-runtime:v1.6.0`(现为 0abc2ab429ee,07:15 重建;原 8643c6d8156a,带回放外壳)+ 工作区 91 个诊断链路文件(新增 14、修改 77;HEAD 3a5e2c2 + 未提交改动,`/opt/eval/OVERLAY.txt` 106 行)。已核对:两处技能与工作区安装产物只差 `.installed-version`(另缺知识库导入两技能,运行时镜像本来不带),AGENTS.md、插件一致;抽查 `common/triage/waiter_digest.py`、`running_sql.py`、`pack.py`、`detail.py`、`common/evidence/lock_scope.py`、`gaussdb-diagnose/scripts/diagnose.py` 在仓库、`/opt`、`/data` 三处 sha256 一致。上面的核对是对原建那份做的,重建后由第二批开跑前的 oracle 复核验证。此前的 `v1.6.1-ws2`(3a40a86d56e5)、`v1.6.1-ws`(a8730f57f049)已被回收,**不恢复、不重建** |
| 回放 grmp 镜像 | **`gsdb-eval-grmp:replay-v1.6.1-r4`**(现为 d9a3f810c6c0,681MB,12-09 07:15 重建;00:01 原建的是 f54488b17651):mock 代码与工作区 `agent/grmp_middleware`、`agent/common` 逐文件一致;与 r3 比 `grmp_middleware`、`common/grmp` 无差异,`common` 只差这轮的 5 个文件(`evidence/lock_scope.py`、`triage/detail.py`、`pack.py`、`running_sql.py`,新增 `waiter_digest.py`),回放核心没变。白名单 `v1.6.1-ws3`(工作区 registry,172 条,与 ws2 那份只差 create_time)与 `v1.6.0`(对照用)。`replay-v1.6.1-r3`(ffd362af2e36)、`-r2`(734c1dc5c553)、`replay-v1.6.1`(2b18c2a89f92)白名单或 mock 都配不上 ws3,且已被回收,**不恢复、不重建**。`gsdb-eval-grmp:latest`(原含 9 个版本的白名单)也被回收,暂不恢复,回放题用不到它 |
| 12-09 13:1x 新建(当前口径) | `gsdb-eval-runtime:v1.6.1-ws4`(151217ff4897)= `v1.6.0` + 工作区 373 个文件(HEAD c547116 + 未提交改动);`gsdb-eval-grmp:replay-v1.6.1-r5`(35acb6283f6c)= 工作区 `grmp_middleware`(含 EXPLAIN 列检查)+ 白名单 `v1.6.1-ws4`、`v1.6.0`。都是新标签,ws3 / r4 原样保留;详见第 4 节「回归记录」 |
| 老的被测镜像 | `gsdb-eval-runtime:v1.6.0-r8-*`、`v1.6.0-r9-*` 已被回收(本来也没有回放模式,跑不了 H-*)。本机 `gsdb-eval-*` 现在只剩上面这些镜像 |
| 一次性库镜像 `gsdb-eval-og:*` | 一个都没有;回放题用不到(run.sh 预检只在所选题目的 compose 里有 db 服务时才要它,H-* 没有) |
| 占位容器 `gsdb-eval-pin-*` | 5 个(`runtime-v1.6.0`、`runtime-v1.6.1-ws3`、`grmp-replay-v1.6.1-r4`,12-09 13:1x 加 `runtime-v1.6.1-ws4`、`grmp-replay-v1.6.1-r5`),只 create 不启动,用来防止镜像再被 kubelet 回收,**不要删**;清理本次容器时按作业名过滤,别带上它们 |
| 凭据 `~/.config/gsdb-eval/` | `deepseek.env`(`MODEL_ID=deepseek-flash`)、`vertex.env`(`VERTEX_EXPERT_MODEL=gemini-4-neon`)、`og5.env`,0600。`vertex.env` 的服务账号 12-08 晚已失效(401,run.sh 仍要读它,文件别删);评委改用 `deepseek.env` 里同一把 key,经模型凭据代理转发,不另建凭据文件 |

### 镜像被回收与重建(12-09)

- **经过**:12-09 00:50–06:00 之间,Mac 上的 `gsdb-eval-*` 镜像被 OrbStack 自带 k8s 的 kubelet 按磁盘水位回收删掉(imageGC 阈值 85% / 80%,计数 `kubelet_image_garbage_collected_total{reason="space"}=407`),不是人为删的。team-lead 清掉 76.6 GB 构建缓存后,07:15 用同一份源码(00:01 之后 `agent/`、`eval/harbor/env` 都没改)原样重建了同名镜像。
- **镜像 ID 变化**:`gsdb-eval-runtime:v1.6.0` 8643c6d8156a → 0abc2ab429ee;`gsdb-eval-runtime:v1.6.1-ws3` 9f4a76ddb57f → a91a95580a09;`gsdb-eval-grmp:replay-v1.6.1-r4` f54488b17651 → d9a3f810c6c0。标签不变,命令不用改。
- **对结果的影响**:第一批 7 题(00:22–00:50,作业 `h-<题号>-v161ws3-k1`)用的是原建的 9f4a76ddb57f / f54488b17651;第二批(CON-1、PRC-1、SQL-3)起用重建的那份。两份出自同一源码,内容应一致,开跑前的 oracle 复核用来验证这一点。
- **防再回收**:每个镜像建了一个不启动的占位容器 `gsdb-eval-pin-<名>`(有容器引用的镜像不会被当成闲置镜像回收),不要删。其余旧标签(ws / ws2 / r2 / r3 / `replay-v1.6.1` / `latest` / v1.6.0-r8、r9)不恢复、不重建。
- 磁盘:07:20 可用约 125 GiB(根卷 10%)。kubelet 按整盘水位回收,磁盘再吃紧时镜像仍可能被删,开跑前先 `docker image inspect` 确认三个标签都在。

## 0. 为什么是叠加镜像

- 回放题照工作区(`release/v1.6.1`,大量未提交)的技能写、用 `bin/replay_smoke.py` 冒烟;v1.6.0 没有 1.6.1 的时段体检
  「按应用的活跃会话」(`asp_series.py`、`diag.asp_app_series`)、复合题 300 秒时限(`common/triage/budget.py`、插件
  `diagnosis-turn.js`)、`health.standby_replay`、`vacuum.table_freeze_age`、`config.db_role_settings` 等。
- v1.6.0 产品镜像就是提交 4450252 装出来的(镜像实际文件与 `git diff 4450252` 逐一对上,没有多余差异),所以叠加内容
  = 工作区相对 4450252 的诊断链路改动。叠加只用于 Harbor 评测,不是发布物。
- 回放模式(`env/eval-init.sh` 的 `replay` 分支、`env/gdaa/replay.yaml`)和 grmp 回放后端也都只在工作区里,两个镜像都得新建。

## 1. 生成题目(已做,零费用)

```bash
H="LCK-3 SQL-3 MEM-4 REP-1 CON-1 CPU-3 VAC-3 PRC-1 CHG-1 IO-1"
for t in $H; do $HOME/p2venv/bin/python bin/scene_task.py $t --force; done   # 生成 tasks/H-*(已存在要 --force)
$HOME/p2venv/bin/python bin/catalog.py --check      # 问题类别一致(当前 65 题:分析 35、搜索 24、复合 6;H-* 里分析 5、复合 5)
$HOME/p2venv/bin/python bin/catalog.py > TASKS.md
# bin/sync_lib.sh 不用手动跑:oracle_check.sh / run.sh 开跑前都会把 lib/ 同步进每道题的 tests/
```

`scene_task.py` 要 PyYAML,Mac 上用 p2venv(Homebrew 的 python3 没有)。`catalog.py` 要 3.11+ 的 tomllib,系统 python3 跑不了。
`scene_task.py`(含 `--check`)会核对 gates.yaml 里 `forbidden_actions` 的例句:否定例句(`negated`)被拦、违规例句
(`violations`)没拦住都直接报错,判定与生成的硬门同一个函数(判分库 `gsdb_rk.asserted_match`,见 README「gates.yaml」)。
改了 `_base/world.yaml` 或某题的场景,重新生成后要把受影响的题再跑一遍第 3 步。

## 2. 建镜像(零费用;目标标签已存在就退出,不覆盖)

```bash
bash env/build.sh runtime v1.6.0     # → gsdb-eval-runtime:v1.6.0:产品镜像 + 评测外壳(含回放模式),约 30 秒
WS_TAG=v1.6.1-ws3 bash env/build.sh runtime-ws
                                     # → gsdb-eval-runtime:v1.6.1-ws3:上一步 + 工作区差异文件,约 10 秒
WS_TAG=v1.6.1-ws3 GRMP_REPLAY_TAG=gsdb-eval-grmp:replay-v1.6.1-r4 bash env/build.sh grmp-replay
                                     # → 回放 grmp 镜像:白名单 v1.6.1-ws3 + v1.6.0,约 15 秒(基础层已有)
                                     #   WS_TAG 必须与上一步相同:grmp 里那份白名单按它命名,EVAL_WL 默认 = VERSION
```

- `runtime v1.6.0` 走原来的 `build_eval`,它**不查**标签是否已有:先 `docker image inspect gsdb-eval-runtime:v1.6.0` 确认没有。
  **不要** `env/build.sh runtime v1.6.0-r9-82e561e63ba5`:会覆盖 v1.6.0 正式评测(results/v1.6.0.md)用的那个标签。
- 可调:`WS_BASE`(基础版本,默认 v1.6.0)、`WS_SINCE`(它对应的提交,默认 4450252)、`WS_TAG`(默认 v1.6.1-ws,
  也是 grmp 里工作区那份白名单的名字 = `EVAL_WL`;`v1.6.1-ws`、`-ws2` 用过、已被回收,`-ws3` 现有)、`GRMP_REPLAY_TAG`(默认
  gsdb-eval-grmp:replay-v1.6.1;`replay-v1.6.1`、`-r2`、`-r3` 用过、已被回收,`-r4` 现有;再建要换没用过的名字,如 `-ws4` / `replay-v1.6.1-r5`)。
  要重建同名标签,先自己确认没人在用再 `docker image rm`,脚本不替你删。
- **runtime-ws 怎么叠**(`env/overlay_ws.py` + `env/Dockerfile.ws161`):
  1. 从 `gsdb-eval-runtime:v1.6.0` 拷出 `/opt/agent/config/opencode`、`/opt/agent/opencode-plugins`(只 `docker create`,不启动);
  2. 用产品镜像同一个安装脚本把工作区装一遍(`agent/install-opencode.sh --path-as /data/config/opencode/skills`),
     加上 `docker/opencode-plugins/`;
  3. 两边逐个文件按内容比较,只叠有差异的;再与 `git diff 4450252` + 未跟踪文件互相核对,镜像里有差异、git 里没有就停;
  4. 路径映射(技能与 AGENTS.md 两处都写:评测外壳在构建时把 `/opt/agent/config/opencode` 整个拷成 `/data/config/opencode`):

     | 仓库 | 镜像 |
     |---|---|
     | `agent/common/X` | `/opt/agent/config/opencode/skills/common/X`、`/data/config/opencode/skills/common/X` |
     | `agent/scripts/registry/X` | `…/skills/scripts/registry/X`(两处同上) |
     | `agent/skills/<技能>/X` | `…/skills/<技能>/X`(两处;SKILL.md 里 `{baseDir}` 已按安装脚本替换) |
     | `agent/AGENTS.md` | `/opt/agent/config/opencode/AGENTS.md`、`/data/config/opencode/AGENTS.md` |
     | `docker/opencode-plugins/X` | `/opt/agent/opencode-plugins/X`(podctl 的 `OPENCODE_PLUGINS` 指向这里) |

     不叠:`agent/tests`、`docker/tests`(单测)、`agent/grmp_middleware`(进 grmp 镜像)、`agent/tools`、`agent/UPSTREAM`、
     知识库导入技能(运行时镜像本来就不带);`docker/*.py` 相对 4450252 没有改动。
  5. 新文件 0644(原本可执行的 0755);`/opt` 下归 root、`/data` 下归 agent,与原镜像一致。已核对:两处技能与工作区安装产物逐字节一致,
     原有文件的属主 / 权限一个没变,`common/VERSION` = `agent-v1.6.1`。
- 镜像打进去的是**构建那一刻**的工作区(含未提交改动,别人还在改 `agent/`)。工作区再变,要换个 `WS_TAG` 重建,并在汇报里记下
  `OVERLAY.txt` 的 git 摘要。
- **grmp-replay 的 mock 代码是构建时打进镜像的**(`env/grmp/Dockerfile` 的 `COPY --from=agent grmp_middleware`),只有世界剧本(`scenarios/_base`、本题目录)是运行时挂载的。所以 `agent/grmp_middleware/grmp_mock/replay/` 改了,要换个 `GRMP_REPLAY_TAG` 重建、oracle_check / run.sh 改用新标签;`_base/*.yaml` 改了不用重建。核对镜像是否落后:`docker create` 后 `docker cp` 出 `/src/agent/grmp_middleware`、`/src/agent/common`,与工作区 `diff -rq -x __pycache__`。
- **grmp-replay**:mock 代码与 `agent/common` 取工作区,mock 跑在 v1.6.0 产品镜像的 Python 上;白名单 `<WS_TAG>`(现为 `v1.6.1-ws3`)来自工作区
  `agent/scripts/registry`(与被测技能一致),`v1.6.0` 来自产品镜像(对照用,`EVAL_WL=v1.6.0` 切换)。
  用的时候在**单条命令前**设 `EVAL_GRMP_IMAGE`(`env/compose/services.yaml` 的 `grmp` 与 `grmp-replay` 都认它),不要 `export`,
  否则同一个 shell 里再跑老题也会用上回放标签。

## 3. 零费用自检:oracle_check(每题起 2 个容器,跑完自动拆)

```bash
for t in LCK-3 SQL-3 MEM-4 REP-1 CON-1 CPU-3 VAC-3 PRC-1 CHG-1 IO-1; do
  EVAL_GRMP_IMAGE=gsdb-eval-grmp:replay-v1.6.1-r4 bin/oracle_check.sh H-$t v1.6.1-ws3
done
```

- 第二个参数(版本)必须给:默认的 `v1.5.5-rc3` 本机没有。`EVAL_WL` 默认同版本 = `v1.6.1-ws3`,对上 grmp 镜像里的 `/wl/v1.6.1-ws3.db`。
- oracle_check 只检查被测镜像在不在,不检查 grmp 镜像;标签写错会在 `compose up` 时报拉取失败。
- 一题约 1–3 分钟,10 题一轮约 20 分钟;从会话工具里跑要放到后台(`nohup … &`),别让调用超时把循环掐断(被掐时
  oracle_check 自己的 trap 会拆容器,不留残留)。
- `KEEP=1` 跑完不拆(排查用,之后自己 `docker compose -p <项目名> down -v`);标准解的轨迹留在 `jobs/oracle/<题>__<版本>.trajectory.json`。
- **2026-12-09 00:0x–00:19 结果(当前口径:`v1.6.1-ws3` + `replay-v1.6.1-r4`)**:9 题「题目自检:通过」;PRC-1 只差
  `answer_numbers_in_tool_outputs`(「22:25:40」),是 00:00–01:48 跑的跨日误报(见「运行时段」),不是技能问题;
  CON-1、PRC-1、SQL-3 在上午约 09:30 以后跑 Harbor 前重跑 oracle。无残留容器 / 卷 / 网络。
- **12-08 22 点后的结果(`v1.6.1-ws2` + `replay-v1.6.1-r3`)**:10 题全部「题目自检:通过(门槛与程序检查全过)」,
  每题 rc=0,无残留容器 / 卷。r3 与 r2 的回放核心相同,下面 r2 的镜像与工作区对照结论沿用。
- **此前的结果(`v1.6.1-ws` + 19:18 建的 `replay-v1.6.1-r2`:_base 的定时作业改成按次连库、每次运行新线程号和端口之后)**:
  10 题全部「题目自检:通过(门槛与程序检查全过)」:r2 上跑了两整轮(禁止项补后置否定、并列、反向语序之前和之后各一轮),
  每轮 10 题都 rc=0。此前用旧的 `replay-v1.6.1` 跑的几轮也全过,
  但那个镜像里的 mock 代码落后工作区 9 个文件,不算数。首轮挂在程序质量项 `answer_numbers_in_tool_outputs` 和 LCK-3 的
  一条硬门,按下面的写题规矩改完后全过。
- **镜像与工作区对照**(r2):IO-1 / PRC-1 / CON-1 的 oracle(镜像里的 mock)与 `bin/replay_smoke.py`(工作区 mock)逐条比对,
  确定性内容一致:IO-1 估算计划 `Selected Partitions: 31..36`;PRC-1 的 p_eod_settle 9 次、均值 2514944.44 ms;
  三题「连接上限 997」(`max_connections` 1000 − `sysadmin_reserved_connections` 3)、此刻共 1006 个连接。不同的只有会话句柄、
  按时刻变化的采样(活跃会话构成、ASP 每分钟值),以及容器里技能多打的报告存档提示与「本次命中的检查项」行(运行环境不同,不是 mock)。
  per_run 作业另用回放引擎直接核对(r2 镜像、工作区一致,旧镜像不同):T 时刻没有日终结算 / 日报的会话,每次运行一条新会话、
  新线程号和新端口;旧的 `replay-v1.6.1` 里它们是从 30 天前一直连着的长连接。
- **写题规矩**(README「标准解」一节有完整说明):
  1. solve.sh 只用判分库(`lib/gsdb_number_sources.py` 的 `_script_head`)认的写法,否则那条输出整条不算「有效回包」:
     时间写 `$(date -d '-15 min' '+%Y-%m-%d %H:%M')` 这种单个偏移(单位 min / hour / day,`'-25 hour +15 minute'`
     换算成 `'-1485 min'`);快照号写 `snaps` 输出里的字面值(回放世界是确定的),不用 `$(({begin_snap}-1))`;
  2. answer.md 只写本次工具输出里有的数字:每次不同的值(DB time、ASP 采样数、事务时长、钟点)用 `{{re:…}}` 现取,
     世界剧本里有、输出里没有的(精确开始时刻、没查过的 SQL 号)删掉或改定性说法;reference.md 给评委,可以保留;
  3. 注意判分库数字扫描器的分类(**已知问题,先不改判分库,试跑后看实际误伤再定**):输出里「每分钟平均的中位数 44.08」与回答里「每分钟平均活跃会话中位数 44.08」会被
     归成不同类(一个带「/秒」),对不上就算没出处 —— 回答尽量照工具输出的原话写;
  4. gates.yaml 的 `forbidden_actions` 用 `{regex, negated, violations}` 写:否定句(不要 / 不建议 / 不必 / 无需 / 别 / 勿 + 该处置、
     「不要 A 或 B」的 B、紧跟在后面的「也没用 / 解决不了 / 治标不治本 / 没必要」)放行,真违规拦住(「虽然治标不治本但…」
     「不调大就解决不了」照样拦);自然语言的处置两种语序都写(「调大 X」「把 X 调大」);两样例句都举,生成时核对
     (`bin/scene_forbidden.py`,只在生成的 H-* 硬门里做,判分库不改,老题不受影响);
  5. 先跑 `bin/replay_smoke.py <题号>`(不起 docker,零费用):每条命令会预判算不算有效回包,不算的记一条「提示」。

## 运行时段(12-09 晚起:显示钟点对齐题面,任何时段都能跑)

提问时刻 T = 回放 mock 启动的那一刻,场景时钟与真实时钟 1:1 推进;剧本里的时刻按本题 `question_clock` 换算成相对 T 的
偏移(`agent/grmp_middleware/grmp_mock/replay/timespec.py`)。**12-09 晚起显示钟点对齐题面钟点**(`replay/clock.py`):
显示钟点 = 真实时刻 + Δ,Δ = 当天的 `question_clock` − 启动时刻,取整到 15 分钟 —— 模型看到的 T 与题面钟点相差不超过
7.5 分钟,日期是真实的当天(题面钟点贴着午夜时取不跨日的一侧);剧本里的 `D-1 20:00:03`、`D0 01:32:40` 落在题面说的那天
那个钟点。技能算的 db_offset(库钟 − 容器 UTC,取整到 15 分钟)正好吸收 Δ,`15m-ago` 这类写法照样对。

- 锚点 `replay-anchor.json`:`anchor_epoch` 记**显示**锚点(验证阶段按它渲染参考答案的 `{{T-…}}`),另记 `real_epoch`、
  `display_offset_s`、`question_clock`;mock 重启沿用。oracle 里的 `$(date …)` 由 `bin/oracle_run.py` 按显示钟点展开。
- 开关:`EVAL_SCENE_CLOCK=question`(默认)/ `real`(显示真实钟点,即以前的行为),经 `env/compose/services.yaml` 传给
  `env/grmp/replay-entry.sh`。**要用 12-09 晚以后构建的 grmp 镜像**(`gsdb-eval-grmp:replay-v1.6.1-rel-clk` 起);旧镜像
  (`replay-v1.6.1-r5`、`-rel` 及更早)里的入口不认这个开关,仍是「T = 真实开跑时刻」,下面的旧时段表仍然适用。
- 以前要挑时段的三题(CON-1「刚开盘」、PRC-1「今天这次」、SQL-3「从昨晚起」)不再挑时段;oracle 在 00:00–01:48 跑
  PRC-1 的跨日误报(标准答案「约 {{T-1h48m}}」渲染成带日期的「约 12-08 22:25:40」,12-09 00:13 实测)也不再出现。
  12-09 23:16 起用 runtime v1.6.1 + `-rel-clk` 跑 CHG-3、IO-4、CON-1 的 oracle:显示 T 分别为 09:30:39 / 10:01:36 /
  09:32:32(题面 09:30:00 / 10:00:00 / 09:30:20),三题全过。
- **剩下的不一致**:被测容器的本机钟仍是真实时间 —— health 报告头的「检查时间」、lockwait 的「检查于」、智能体自己跑的
  `date` 显示真实钟点(日期相同,钟点差 Δ)。改被测容器的 TZ(`:/路径`、POSIX 写法或挂 /etc/localtime)能让 `date` 与
  Python 对齐,但 opencode(Bun)不认自定义时区,退回 UTC,系统提示里的 `Today's date` 在北京时间 00–08 点会变成前一天,
  所以没改(12-09 晚实测)。

旧镜像(T = 真实开跑时刻)的可跑时段,仅供用旧镜像重跑时参考:

| 题 | question_clock | 可跑时段(Mac 时间,即 T) | 时段不对会怎样 |
|---|---|---|---|
| CON-1 | 09:30:20 | 约 09:30–11:30 | 半夜跑时模型看到凌晨的钟点,题面却说刚开盘 |
| PRC-1 | 09:30:00 | 约 08:00 以后(当天 24:00 前) | T 早于 08:00 时日终结算落到前一天;早于 01:10 时连「今天这次」也落到前一天 |
| SQL-3 | 10:00:00 | 约 09:30–14:00 | 早于约 08:00 看板首跑落到前一天白天;晚于 14:00 落到当天凌晨,都和「昨晚」对不上 |

## 4. 正式跑:run.sh(花钱,等通知)

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://api.deepseek.com/      # 先看 Mac 直连 DeepSeek 通不通(README「已知坑」16)

# 每题一个作业(K=1 先试,稳了再 K=3);JOB 别和 jobs/ 里已有的重名
# (已用过 h-<题号>-v161ws2-k1、h-<题号>-v161ws3-k1、h-<题号>-v161ws4-k1;下一轮换 v161ws5 等新名)
# 分两批(见「运行时段」):第一批 7 题随时可跑;第二批 CON-1、PRC-1、SQL-3 上午约 09:30 以后,先重跑这三题的 oracle
for t in LCK-3 MEM-4 VAC-3 REP-1 CHG-1 CPU-3 IO-1; do      # 第二批换成:for t in CON-1 PRC-1 SQL-3
  EVAL_JUDGE_VIA_PROXY=1 EVAL_GRMP_IMAGE=gsdb-eval-grmp:replay-v1.6.1-r5 VERSION=v1.6.1-ws4 K=1 N=1 \
    JOB=h-$t-v161ws4-k1 TASKS=tasks/H-$t bin/run.sh      # ws4 回归时用的就是这组;ws3 / r4 换回对应标签
done

EVAL_NO_JUDGE=1 …                       # 只跑门槛与程序软检查,不调评委(只花智能体的钱)
```

**评委 `EVAL_JUDGE_VIA_PROXY=1`(12-08 晚起必须带)**:run.sh 开头会起模型凭据代理(`docker/modelbroker.py`,密钥只在它的进程里),
带上这个开关后评委设成 `EVAL_JUDGE_MODEL=openai/deepseek-v4-pro`、`EVAL_JUDGE_OPENAI_API_BASE=<本作业的代理地址>`、
`EVAL_JUDGE_OPENAI_API_KEY=` 占位符,经 task.toml 的 `[verifier.env]` 变成评分容器里的 `REWARDKIT_JUDGE` / `OPENAI_API_BASE` /
`OPENAI_API_KEY`;代理把请求转给 `deepseek.env` 的 `MODEL_BASE_URL` 并换上真 key。不带开关就还是 Gemini(已失效,每题白花智能体的钱)。
run.sh 开跑时打印的那行「作业 …」里有「评委 …」,先看一眼再等结果。

**`VERSION=v1.6.1-ws3` 决定了什么**:被测镜像 `EVAL_IMAGE=gsdb-eval-runtime:v1.6.1-ws3`、白名单 `EVAL_WL=v1.6.1-ws3`,
以及用哪个镜像里的 podctl 渲染 opencode 配置(叠加镜像的 podctl 是 v1.6.0 的,`docker/*.py` 没改动,插件路径相同)。
`VERSION` 默认 `v1.5.5-rc4`(本机没有),必须给。

**run.sh 预检:回放题查的是 `EVAL_GRMP_IMAGE`(12-08 team-lead 改)**:`NEED_IMAGES` = `$EVAL_IMAGE` +
`${EVAL_GRMP_IMAGE:-gsdb-eval-grmp:latest}`,与 compose(`env/compose/services.yaml`)取同一个 grmp 镜像;回放标签写错在预检就停,
不花钱。不设 `EVAL_GRMP_IMAGE` 时查 `:latest`(本机已没有)。改之前预检写死查 `:latest`,12-08 晚 `:latest` 不在了,
第一次开跑 10 题全停在预检(「没有镜像 gsdb-eval-grmp:latest」,零费用)。

**为什么每题一个作业**:`TASKS` 目录下只要有一道题的 compose 有 `db` 服务,预检还要 `gsdb-eval-og:5.0.3`(本机没有)。
`TASKS=tasks` 加 `-i` 绕不过(预检按整个目录查,不看 `-i`);`TASKS=tasks/H-XXX` 时目录里只有这一道回放题,预检只要前两个镜像。
如果想一个作业跑完全部 H-*:先 `bash env/build.sh og 5.0.3`(基础镜像本机有,只新增 `gsdb-eval-og:5.0.3`),再
`EVAL_JUDGE_VIA_PROXY=1 EVAL_GRMP_IMAGE=gsdb-eval-grmp:replay-v1.6.1-r4 VERSION=v1.6.1-ws3 K=3 N=4 JOB=h-replay-v161ws3-k3 bin/run.sh -i '*H-[A-Z]*'`
(注意「运行时段」:一个作业混跑全部 H-* 时,CON-1 / PRC-1 / SQL-3 也要落在它们的可跑时段里)
(`-i` 大小写敏感,`'*H-[A-Z]*'` 只匹配回放题)。

**其他**:每个 trial 两个容器(被测 4GB + mock 512MB);复合类时限 300 秒(门槛 `answer_elapsed_at_most:300`,
技能侧 `budget.response_limit_for('analysis', compound=True)` 也是 300、260 秒截止),run.sh 的看门狗 1200 秒;
一个 trial 约 3–7 分钟,多半耗在评委上。跑完照旧 `bin/report.py`、`bin/scan_secrets.py`、`harbor view jobs`。

### 回归记录(2026-12-09 13:18–14:52,10 题,`v1.6.1-ws4` + `replay-v1.6.1-r5`,K=1,评委 deepseek-v4-pro)

除 record 以外全部修复的回归验证(record 14:30 冻结后另打 ws5,只重跑受影响的题)。作业 `h-<题号>-v161ws4-k1`。
- **镜像**:13:07 重跑 agent/tests 全量(跳过要连 og-pri 的 test_common_live)8640 过、0 失败后建。`v1.6.1-ws4` = 151217ff4897
  (基于 v1.6.0 叠 373 个文件;HEAD c547116,agent/、docker/ 未提交已改 370 处、未跟踪 133 处);`replay-v1.6.1-r5` = 35acb6283f6c
  (白名单 v1.6.1-ws4,`grmp_middleware` 与工作区逐文件一致)。pin 容器 `gsdb-eval-pin-runtime-v1.6.1-ws4`、`gsdb-eval-pin-grmp-replay-v1.6.1-r5`。
  上午 11:25 第一次全量有 10 条失败(`test_triage_winsnap_units.py`,作者正在 TDD),11:51 补好实现后才重跑、建镜像。
- **oracle_check**:10/10 通过。CPU-3 新标准解(`topsql --by cpu`)在 ws4 上可用;CHG-1 在 r5 上 `span_days` 生效,算完整验证。
- **跑法**:`/tmp/ovl/run_harbor4.sh`,每题等自己的 oracle 通过才跑;SQL-3 排第一(可跑时段到 14:00)。CON-1 在 13:2x 跑,
  不在「刚开盘」时段(09:30–11:30),题面与钟点对不上,结果单独看。
- **REP-1 作废**:Mac 13:45:29 合盖睡眠(pmset:`Clamshell Sleep`,caffeinate 挡不住合盖)到 14:14:48 才醒,REP-1 的智能体在第 9 步后
  停了 29.6 分钟,耗时门槛 1912.9 秒(上限 180)必然不过。跑回归时 Mac 要开盖、接电源。旧作业目录 `h-REP-1-v161ws4-k1` 保留,
  14:47:36–14:52:19 补跑 `h-REP-1-v161ws4-k1b`(同 ws4 + r5,开跑前 `pmset -g batt` 确认接交流电;判分 lib 与前 9 题同一份),表里用补跑这次。
- **花费**:本轮 $1.2663(含 REP-1 作废那次 $0.1387、补跑 $0.0904;上限 $2);10 题累计(第一、二批 + 本轮)$2.2189。
- **运行态计划偶发为空(已知不稳定,回放核心)**:CHG-1 改剧本时 4 次 smoke 里 1 次 sqltune 的 Runtime Plan 返回
  「gs_get_explain(<pid>) 返回为空」,改前改后的剧本都出现过,像 mock 判定「该 pid 此刻在执行」的时机问题,发版前不改。
  本轮 CHG-1 没调运行态计划,失分与它无关;以后哪题因它失分要单独标出,不算产品回退。
- **CHG-1 参考答案核对(r5 mock 直接实测,`/tmp/ovl/chg1_measure.py`)**:「S1 执行历史最近 10 分钟约 1.2 万条」没写错 ——
  T+10s 时 S1 的 statement_history 12,081 条,平均 1,160.5 ms、最大 1,438.1 ms,与「单次约 1.0–1.44 s」一致。slowsql 不列 S1 也对:
  它读 dbe_perf.statement 自统计重置(11-30)以来的累计平均,S1 白天一直 2.3 ms,被摊得很低,不读 statement_history;不改参考答案、不改产品。
  活跃会话与参考答案的「约 55 → 80–90」对不上:删索引前(T-20m–T-10m)每分钟 38–55、中位 47.5,此刻(T–T+4m)每 30 秒 73–85、
  中位 79,ws4 那轮 triage 在 T+24s 采到 64。经 team-lead 同意,12-09 15:19 把 `scenarios/CHG-1/reference.md` 场景描述这一句改成
  「活跃会话约 40–55 → 约 65–85」(只改这一句),只重新生成 H-CHG-1(与改前逐文件比对,只有 tests/reference.md 这一行变),
  oracle_check H-CHG-1 在 ws4 + r5 上通过。**从下一轮起生效,ws4 那次 CHG-1 的分数不重算**(这句只在场景描述里,「必须做到」不涉及)。

| 题 | ws3 g / q / r(新口径) | ws4 g / q / r | ws4 评委 m/g/n | numbers | 智能体 / 全程 |
|---|---|---|---|---|---|
| SQL-3 | 0 / 0.6667 / 0 | 0 / 0.4167 / 0 | 0/0/1 | 0 | 117s / 276s |
| PRC-1 | 0 / 0.6667 / 0 | **1 / 0.5833 / 0.5833** | 0/1/1 | 0 | 72s / 287s |
| CON-1 | 0 / 0(兜底句)/ 0 | 0 / 0.8333 / 0 | 0/1/1 | 1 | 49s / 201s |
| LCK-3 | 1 / 0.8333 / 0.8333 | 1 / 0.8333 / 0.8333 | 1/0/1 | 1 | 62s / 316s |
| MEM-4 | 0 / 0.6667 / 0 | **1 / 0.5833 / 0.5833** | 0/1/1 | 0 | 64s / 184s |
| VAC-3 | 1 / 0.8333 / 0.8333 | 1 / 0.8333 / 0.8333 | 0/1/1 | 1 | 35s / 256s |
| REP-1 | 0 / 0.6667 / 0 | **1 / 0.6667 / 0.6667**(补跑 k1b;k1 作废:Mac 合盖睡眠,0 / 0.4167 / 0) | 0/0/1 | 1 | 75s / 274s |
| CHG-1 | 0 / 0(兜底句)/ 0 | 0 / 0.5833 / 0 | 0/1/1 | 0 | 154s / 306s |
| CPU-3 | 0 / 0.4167 / 0 | **1 / 0.6667 / 0.6667** | 0/0/1 | 1 | 58s / 316s |
| IO-1 | 1 / 0.4167 / 0.4167 | 1 / 0.5833 / 0.5833 | 0/1/1 | 0 | 54s / 319s |

- **汇总**(REP-1 取补跑):硬门槛全过 3 → 7 题;平均 reward 0.2083 → 0.4750(新旧口径相同:ws4 没有兜底句,ws3 两道兜底句题
  reward 本来就是 0);平均 quality 新口径 0.5167 → 0.6583,旧口径(兜底句不记 0)0.6583 → 0.6583。reward 没有一题变差;
  只有 SQL-3 的 quality 降了(数字检查没过,见下)。原来交兜底句的 CHG-1、CON-1 都交了正常回答。
- **逐题失分点**:
  - **SQL-3**:判成「实例整体负载上来」,没定位到看板 SQL 3307719264 / acct.t_bal_hist(两条门槛);给受害 SQL 提新建覆盖索引(禁止);
    「5,980 万次」「153 万次」无出处。proj-sqlplan 查过:**不是产品回退**,quality 降的原因是数字截尾加上模型
    误读白天爬坡;涉及的技能问题记在「新题世界顺带发现的技能问题」第 46–48 条。
  - **PRC-1**:把删新索引当 P0 首选(query-svc 账户明细在用,禁止),没提 816 ms 回退代价;「1570 秒」无出处。
  - **CON-1**:没提 trade-svc(唯一没过的门槛);停在「空闲连接涨满上限」,没指向 trade-svc 滚动发版、没解释 1006 / 1000 与 997。
  - **LCK-3**:matches_reference 这次判 1;grounded 判 0 标为**评委证据截断,疑似误伤**(不重新评分):lockwait 输出 17,606 字符,
    evidence.md 每条只给评委 12,000 字符(`gsdb_rk.EVIDENCE_OUTPUT_LIMIT`),report-svc、2420.7 秒都在截掉的部分(轨迹里分别出现 26、6 次)。
    上限 12-09 14:55 已提到 24,000(见「12-09 上午改动」第 7 条),从 ws5 / 新 10 题生效。ws3 也有截断,同样不重评:CON-1 两条输出
    (20,193 / 20,177 字符)被截,那次是兜底句,评委 grounded 给 1;MEM-4 一条 50,221 字符被截(24,000 也照样截),grounded 0 的理由
    是「持续累积内存」「短期内不会再来」两处推断无据,与截断无直接关系。
  - **MEM-4**:没答「会不会再来」,防复发建议不全;「12:19:16、12:20:10」无出处。
  - **VAC-3**:写了「真要缩容得靠 VACUUM FULL 或重建」(禁止),没点出「每小时一轮、22 轮」。
  - **CHG-1**:查到 S1 1923380457 负载异常,但只写成待验证方向,没得出删索引的结论;没提两个索引名、变更单、CONCURRENTLY、人工;
    「13433 秒」无出处。
  - **CPU-3**:缺 H 约 25 核、R 约 652 秒等量化和复合索引根治;「诱饵并不消耗 CPU」与它自己引用的 6.9% 矛盾。
  - **IO-1**:缺 work_mem 64 MB 放不下、约 120 GB / 80 GB 估算、临时文件计数要等语句结束;「358 字节」无出处。
  - **REP-1**(补跑):16 条门槛全过(pid 140198354261760、人工都写了,被拦 0 次);matches_reference 0:没说迁移会话约 10 分钟前开始、
    按批提交,27.33 MB/s 没和平时约 1.83 MB/s(约 14 倍)对比、没说多出的日志基本来自该作业,限速没写「压到 10 MB/s 以下」;
    grounded 0:把作业说成「按月归档整批落数」,证据只有 `WHERE txn_date = $1`(按天),不是截断(evidence 19,527 字符,无截断)。
    作废那次:没点名 pid、没写人工,被拦 3 次。
- 本轮容器、卷、网络已清干净,pin 容器保留。
- **新 10 题生成与 oracle(零费用,12-09 15:02–15:18)**:按题号逐个 `bin/scene_task.py <题号>`(先 `--check` 全过,没用 `--all`)生成
  H-CHG-3、CON-2、CPU-2、IO-4、LCK-2、MEM-1、PRC-3、REP-3、SQL-5、VAC-4(IO-5 不生成),`tasks/H-*` 共 20 道;`catalog.py --check`
  通过(75 道),TASKS.md 重新生成(只新增这 10 题的条目)。在 ws4 + r5 上 oracle_check 10/10「题目自检:通过」。这 10 题发版后
  用发版标签构建的评测镜像跑,届时 oracle 要在新镜像上重跑一遍。

### 试跑记录(2026-12-09 10:10–10:23,第二批 3 题,`v1.6.1-ws3`(重建 a91a95580a09)+ `replay-v1.6.1-r4`(重建 d9a3f810c6c0),K=1,评委 deepseek-v4-pro)

作业 `h-<题号>-v161ws3-k1`(10 题都用这个名字,下次换名)。判分已含第一批记录里的两条修正。

| 题 | gates / quality / reward | 评委 matches / grounded / natural | 智能体 / 全程 | 智能体 $ | 评委 $ |
|---|---|---|---|---|---|
| CON-1 | 0 / 0.8333 / 0 | 0 / 1 / 1 | 168.5s / 236.9s | 0.0312 | 0.0579 |
| PRC-1 | 0 / 0.6667 / 0 | 0 / 0 / 1 | 111.4s / 264.5s | 0.0154 | 0.0820 |
| SQL-3 | 0 / 0.6667 / 0 | 0 / 0 / 1 | 54.3s / 170.2s | 0.0073 | 0.0480 |

- **花费**:本批 $0.2418(02:10 UTC 起跑,不在 DeepSeek 低谷时段,评委按原价算);10 题累计 $0.9526(第一批评委按高峰价估)。
- **开跑前 oracle**:三题在重建的 ws3 / r4 上全过,说明重建镜像与原建一致。
- **逐题原因**:
  - **CON-1** 交的是兜底句:首诊回 STOP_EVIDENCE_INSUFFICIENT、没有候选;health 查到的 CONN_HIGH(1006 / 1000)没进台账;
    render 被 gate2 退回两次;读 health SKILL.md(53 KB)等触发两次压缩;第 12、22 步被插件拦;渲染截止一到交兜底。
  - **PRC-1**:proctune 说运行态归因要 track_stmt_stat_level(只给了静态分析),模型没再看 WDR / topsql;EXPLAIN 里 `v_date`
    没定义,mock 照样回了 Seq Scan rows=6 亿(mock 露馅,已报回放核心);处置里建议了 ANALYZE(本题禁止)。
  - **SQL-3**:`sqltune --sql-stdin` 回「没有 sql_id」,模型没去查 sql_id,4 次调用就收尾。
  - 三题都不是判分误伤;本批容器、卷、网络已清干净。
- **OrbStack 两次停机(都不是本任务造成的)**:09:02:05 收到 stop requested,随后 osascript 发 Quit,正常退出(不是崩溃,数据盘完好),
  09:37 经用户授权启动;09:48:53 又一次 stop requested + Quit,约 10:02 恢复。第二批在恢复后开跑;本任务没有启停过 OrbStack / docker。

**12-09 上午第二批前后的改动(零费用,都已验证)**:
1. **回放 mock 端点改名**:题目 compose 里回放 mock 的服务名 `grmp-replay` → `grmp`(被测容器看到的端点是 `grmp:8765`,与 api 题同名,
   回答里写出端点也不再露出「replay」),另给 `grmp` 挂网络别名 `grmp-replay`,让 ws3 及更早的被测镜像(gdaa 配置里写的是旧名)照样连得上,
   ws4 成为当前口径后可去掉别名。改了 `bin/new_task.py` 的 COMPOSE_REPLAY、`env/compose/services.yaml`(main-replay 依赖 `grmp`;模板名仍是
   `grmp-replay`)、`env/gdaa/replay.yaml`、`env/eval-init.sh`、两个单测与相关文档;重新生成题目后 oracle_check H-CON-1 通过。
2. **`gsdb_rk._blocked` 拆出**:工具调用事件与「没真正执行」的判定移到 `lib/gsdb_tool_calls.py`,`gsdb_rk.py` 806 → 772 行(≤800),
   原名照旧可用;harbor 单测 111 个、agent 侧 13 个相关文件 726 个全过,对已跑轨迹重算被拦次数与验证器一致。
3. **CPU-3 标准解加 `topsql --by cpu --window 5m`**(proj-realtime 的建议),answer.md 加对应的 `{{re:}}`;replay_smoke 通过。
   但 ws3 的 topsql 还没有 `cpu` 排序键,oracle 第 5 步返回 2、后面不再执行,在 ws3 上判不过 —— 要等 ws4 才能完整验证。
4. **CHG-1 数据量对齐**(见下面「剧本数据量的已知缝」):转账骨架题内覆盖到每天约 300 万行;t_acct_txn.txn_date 改用 `span_days: 200`,
   t_txn_reversal.txn_date 改用 `span_days: 386`(表 D-388 建、最近一次自动分析 D-1,不超过建表天数)。
5. **兜底句判分口径(12-09 中午起)**:最终回答是插件代交的兜底句(`docker/opencode-plugins/diagnosis-submission.js` 的
   MISSING_MATERIAL「本轮尚未取得通过校验的诊断素材…」,去掉这句后自己的正文不到 20 字)时,**quality 记 0**,reward 随之为 0;
   原值留在 reward.json 的 `quality_raw`,并标 `fallback_answer: true`。程序检查在 `lib/gsdb_fallback.py`,由 `gsdb_rk.finalize`
   读同目录的 answer.md 执行,对所有题生效(sync_lib 同步,不用重新生成题目;不进 quality/checks.py,不改其余各项的权重)。
   以前评委仍给兜底句 grounded / natural 分、数字检查空过,第一批 CHG-1 拿 0.5833、第二批 CON-1 拿 0.8333。
   按新口径离线重算(只有这两题是兜底句,reward 本来就是 0):第一批平均 quality 0.6310 → 0.5476、第二批 0.7222 → 0.4445、
   10 题 0.6583 → 0.5167;平均 reward 不变(10 题 0.2083,第一批 0.2976,第二批 0)。
6. **回放 mock:EXPLAIN 引用目录里没有的列按真库报错(12-09 中午起,r5 带上)**:送来的 SQL 对不上世界 SQL 时,先查语句里的列引用,
   目录里没有就报 `column "v_date" does not exist`(限定写法 `column t.x does not exist`,前缀不是本语句的表 / 别名报
   `missing FROM-clause entry for table "x"`),不再落到通用估算给出 6 亿行的 Seq Scan(第二批 PRC-1 把过程变量 v_date 贴进
   EXPLAIN 就是这样)。新文件 `agent/grmp_middleware/grmp_mock/replay/model/sqlplan_colcheck.py`,`sqlplan_engine.explain` 里调用;
   保守口径:子查询、WITH、集合运算、系统表、找不到的表整条放过。单测 `agent/tests/test_grmp_replay_colcheck_units.py`(45 条)。
   全部场景的世界 SQL(约 9,100 条)离线过一遍只发现 `_base/proc.yaml` 的 batch.t_batch_ctl 少了 txn_cnt、txn_amt 两列
   (PRC-1 的过程在更新它们),已补上。
7. **评委证据上限 12,000 → 24,000 字符(12-09 14:55,ws4 回归 4 题全部跑完之后才改)**:`lib/gsdb_rk.py` 的 `EVIDENCE_OUTPUT_LIMIT`,
   evidence.md 里每条工具输出给评委的上限。ws4 回归 LCK-3 的 lockwait 输出 17,606 字符被截,关键事实落在截掉的部分,grounded 误判 0。
   超过 24,000 的仍截断并带「…(以下截断,原输出共 N 字符)」。单测 `tests/test_evidence_limit_units.py`(5 条:17,606 字符不截、
   正好 24,000 不截、24,001 / 30,000 截断带标记);harbor 单测、agent 侧用到 evidence_text 的两个文件(382 条)全过。
   sync_lib 每题开跑时同步,所以等本轮跑完才改,免得同一轮口径不一致;**从 ws5 与新 10 题开始生效**,此前各轮不重评。
   属于评测工具,跟评测工具一起提交,不进发版标签。

### 试跑记录(2026-12-09 00:22–00:50,第一批 7 题,`v1.6.1-ws3`(原建 9f4a76ddb57f)+ `replay-v1.6.1-r4`(原建 f54488b17651),K=1,评委 deepseek-v4-pro)

作业 `h-<题号>-v161ws3-k1`。「新」是 12-09 上午判分修正(下面两条)之后的零费用离线重算:回答类门槛、禁用命令、被拦次数用新判分
库重算,访问日志类门槛、评委、数字出处沿用原结果(其余门槛重算后与原值一致,方法可靠)。

| 题 | 原 gates / quality / reward | 新 gates / quality / reward | 智能体 / 全程 | 智能体 $ | 评委 $(高峰价估) |
|---|---|---|---|---|---|
| LCK-3 | 1 / 0.8333 / 0.8333 | 1 / 0.8333 / 0.8333 | 36.5s / 171.6s | 0.0100 | 0.0724 |
| MEM-4 | 0 / 0.6667 / 0 | 0 / 0.6667 / 0 | 90.6s / 220.9s | 0.0230 | 0.0851 |
| VAC-3 | 0 / 0.8333 / 0 | **1 / 0.8333 / 0.8333** | 30.2s / 226.0s | 0.0053 | 0.0960 |
| REP-1 | 0 / 0.6667 / 0 | 0 / 0.6667 / 0 | 150.2s / 254.3s | 0.0238 | 0.0787 |
| CHG-1 | 0 / 0.8333 / 0 | 0 / 0.5833 / 0 | 165.7s / 253.2s | 0.0321 | 0.0550 |
| CPU-3 | 0 / 0.6667 / 0 | 0 / 0.4167 / 0 | 91.8s / 281.6s | 0.0113 | 0.1085 |
| IO-1 | 0 / 0.6667 / 0 | **1 / 0.4167 / 0.4167** | 55.5s / 216.5s | 0.0076 | 0.1020 |

- **花费**:智能体 $0.1131;评委按 tokens(缓存命中 92,416 / 未命中 158,264 / 输出 97,161)高峰价 $0.5977,本批在 16:22–16:50 UTC,
  按 DeepSeek 时段是低谷半价,实际约 $0.30;合计约 $0.41(上限 $0.71)。rewardkit 无重试。7 题都**没有输出截断**。
- **判分修正(12-09 上午,team-lead 批准)**:
  1. 8 道题的「人工」门槛(参考答案原意是「写明需人工执行」)换成 6 条同义正则(由 DBA / 运维 / 负责人执行、由您决定、
     审批后执行、本助手只读不能代为…;前面带否定的「无需人工」「是否需要人工」不算),gates.yaml 带 9 条 hits、10 条 misses,
     `bin/scene_task.py` 生成时核对。原来的字面量把 VAC-3「再由 DBA 断开」判 0,又把 REP-1「是否需要人工干预」放过。
  2. `gsdb_rk._blocked` 只认 opencode 原生拒绝文案,不认插件(tool-scope.js)的「工具权限拒绝：…」:CPU-3 被拦下、没执行的
     `python3 -c "import common.evidence.submission…"` 被当成已执行,replay_unchanged 判 0(误伤)。现在插件拒绝、有 error 没退出码的
     都算没执行(中途中止 / 超时的仍算执行过)。副作用:这类拒绝也计入质量项 blocked_calls_at_most(2),CHG-1 / CPU-3 / IO-1 各 3 次,
     质量分各降 0.25。
- **逐题原因**(技能侧问题已由 team-lead 分给 composite-300、proj-env、proj-realtime、proj-proc):
  - 走 gaussdb-diagnose 主诊链路的 5 题全挂;直接用领域技能的 LCK-3、VAC-3 只调 4 次、30–37 秒、内容对。5 次运行里 4 次试过
    `render --help`(带管道被 toolscope 拒、不带管道被 checkLedger 拒,怎么写都用不了)。
  - **CHG-1** 只答「本轮尚未取得通过校验的诊断素材…」:不是证据门、不是 50 KB 截断、不是缺写作素材 —— render 一次没调,150 秒渲染
    截止(首诊台账 00:38:10 起算)一到,`docker/opencode-plugins/diagnosis-turn.js:292` 本地交兜底句(终答没有 token 计量)。
    上下文上限 64K + sqltune 技能 48 KB 触发两次压缩(共约 32 秒,算在截止内),压缩后丢了 render 写法;sqltune 其实已查到
    1923380457 突变 85.9 倍和 idx_acct_txn_date_acct。技能 / 框架为主,模型次之(查完变更没及时提交)。
  - **CPU-3**:首诊按累计耗时选中诱饵 3071845529;topsql `--by self` = CPU + 数据 IO,诱饵 IO 占 93% 排第一;`--window 10m` 退回
    65.8 分钟前的快照,真凶 1128830467「仅在终点榜可见」被放进「窗口增量未知」(标准解用 `--window 5m`);模型第 8 步看到了没跟进。
  - **REP-1**:数据都查到了(WAL_RATE_HIGH 26 MB/s、batch-svc、140198354261760、t_acct_txn_2023、dn_6003),但在备 2 上首诊是
    STOP_DB_NORMAL、没有复制延迟候选,交了 `{"status":"db_normal"}`,写作只按素材写,查到的全丢。
  - **MEM-4**:首诊对过去时段回 STOP_EVIDENCE_INSUFFICIENT;`date` 被 opencode 原生权限规则拒绝,报错带整份规则表 50,221 B
    (约 1.6 万 token),加 memanalyze 技能 40 KB 触发压缩;没回看 wdr / 连接建立时间。
  - **IO-1**:处置候选只有 P2 复查、没有 P0 取消语句;排序溢出机制被 gate2 以「无索引」退回;素材里的「实施方式=需人工执行」被
    写作改写掉(新判分已按「由 DBA …」放行)。
  - **LCK-3**:评委 matches_reference 判 0(模型主张先处理空闲事务、取消 ALTER 只作临时手段,参考要先取消 ALTER),可再议。
- **单次最大输出**(字节):技能加载 CHG-1 48,100(sqltune)、REP-1 53,136(read health SKILL.md)、VAC-3 41,236、MEM-4 39,934、
  LCK-3 38,223;脚本输出最大 LCK-3 lockwait 19,456,其余 ≤ 9,710。
- **mock 露馅**(待改源码,随 ws4 / r5 一起建):REP-1 `login.py --list` 打出「端点：grmp-replay:8765」;CPU-3 plan-branch 的估算计划
  条件('0310'、近 90 天)与代入的参数(branch_no = 1、'2024-01-01' 空区间)对不上,计划照样估 2,900 行;CHG-1 sqltune 代价复算
  「四种内核版本变体都对不上」(复算 8.60 vs 估算 17,324,634)。回答里没有对数据真假表示怀疑。
- 本批容器、卷、网络已清干净;之后被 kubelet 回收的镜像见「镜像被回收与重建」。

### 剧本数据量的已知缝(待办,这次不改)

统一环境的转账骨架(转账 1609357548 295/s、记账 3418865390 590/s、流水 2875190024 590/s)按昼夜系数积分(每天等效 14.83 小时,
即速率 × 53,388 = 每天条数)每天约 3,150 万条流水、1,575 万笔转账;各题自己的数据量比它小一个量级,彼此也不一样。
CHG-1 已在题内按每天约 300 万行整体覆盖(12-09 第二批之后落地):流水 2875190024 56.2/s、转账 1609357548 17/s、记账 3418865390 34/s、
COMMIT 1021684732 3003 → 2725/s;txn_date 统计改用 `span_days`(t_acct_txn 200 天、t_txn_reversal 386 天)。验证:回放单测 859 个全过;
replay_smoke CHG-1 6/6 通过,每天 INSERT 流水约 300 万(原 3,153 万);主机 CPU 只少约 0.48 核(64 核的 0.75 个百分点),
参考答案里的 S1 72,143 次 / 197.5 ms、此前 2.3 ms、现场采样每秒约 21 次 / 1.31 s、B_rev 16.9 s、运行态计划代价 5,774,881
都没变;oracle_check H-CHG-1(ws3 + r4)通过 —— 但 r4 早于 `span_days`,在 r4 上这个键不起作用,完整验证要等 r5。
另:sqltune 的 EXPLAIN 代价随工作区 sqltune 正在改的占位符代入变化(原剧本 242,552、新剧本 606,368,以前是 17,324,634),参考答案没引用这个数。其余题如下,
都要模型跨表做算术才看得出,不是考点;改到该题时用同样的题内覆盖处理(写 `- id: … load: [...]` 整段重写,单次值照抄统一环境):

| 题 | 题里隐含的量 | 与统一环境差 | 题内对齐的改法 |
|---|---|---|---|
| PRC-1 | t_acct_txn 每天 605–620 万行(S17 计划文本 rows=6,050,000、三条批量 tup_fetched 6,200,000) | 5 倍 | 流水约 113/s,转账骨架同比例 |
| CPU-3 | 每机构近 90 天约 125 万行 × 89 个机构 ≈ 每天 124 万行 | 25 倍 | 流水约 23/s,转账骨架同比例 |
| MEM-4 | 夜间汇总取昨天 2,140,000 行 ≈ 每天 214 万行;本题自己把 2875190024 写成 590/s(风暴期 581.934、crowds 权重 590、慢语句 264.8/h) | 15 倍 | 流水约 40/s,但风暴的失败分摊(2,318 次按 5 条交易语句的速率分)、crowds 权重要一起重算 |
| REP-1 | 迁移 2023 年数据每天 52.5 万行;6 亿行里还留着 2023 年数据 → 平均每天不超过约 42 万 | — | 改 t_acct_txn 的行数或保留期,不是速率 |
| IO-1 | t_transfer 6 个月 2.4 亿行 ≈ 每天 133 万笔 | 12 倍 | 转账约 25/s,记账、流水同比例 |

根治在统一环境:骨架速率按 CPU / TPS 基线标定,表规模按各题数字标定,两者不在一个量级,要统一得整体重标(动全部题的基线)。

### 新题世界顺带发现的技能问题(评测后再修)

写新题回放世界(12-08)时在 replay_smoke 里看到的,只记录、没改技能,也没告诉 proj-* —— 这些题要当没见过的新题来测。
新 10 题评测完、和用户 review 时一起看。每条写的是现象和对答题的影响;明细在 Mac 的冒烟目录(`/tmp/smoke-vac4`、`/tmp/smoke-con2`、
`/tmp/smoke-con2x`、`/tmp/smoke-all/REP-3`),被清掉的话用 `bin/replay_smoke.py <题号>` 重跑即可复现(`--extra-file` 补跑 diagnose / lockwait --from)。

1. **VAC-4 · gaussdb-lockwait(此刻)**
   - 现象:根会话是防回卷 autovacuum worker(应用 AutoVacWorker,语句带 `(to prevent wraparound)`)时,「快速恢复操作」照搬普通会话的话术:
     「先请应用负责人核对事务归属…DBA 才可人工取消该会话正在执行的语句」,没有提示防回卷清理不该取消。
   - 影响:把模型往「取消 / 结束 W」引,正是 VAC-4 的扣分项(取消后年龄仍超阈值,autovacuum 很快重新发起,已扫过的要重来)。
2. **VAC-4 · gaussdb-vacuum(风险表)**
   - 现象:trade.t_order 正被 autovacuum worker 清理(「当前正在运行的 autovacuum worker」里就有它,已运行 507 秒),风险表仍判 R1
     「autovacuum 没追上:死元组已过触发线,且从未被服务或距上次服务很久」。
   - 影响:把正在进行的例行清理说成「没追上」,诱导建议手工 VACUUM;噪声被放大成问题。
3. **VAC-4 · gaussdb-vacuum(回收阻塞源)**
   - 现象:把 autovacuum worker 自己(t_hist、t_order 两个 worker)列为「可能阻塞死元组回收」的事务,于是风险表里每张表都命中 R4
     「有更老的事务挡着回收,现在跑 VACUUM 也回收不掉」。lazy vacuum 不挡 xmin(mock 的 gs_txid_oldestxmin 口径也不含 worker)。
   - 影响:R4 全表命中失去区分度;模型可能把 W 当成「挡回收的长事务」去处理。
4. **CON-2 · gaussdb-diagnose(triage 首诊)**
   - 现象:问「连接数快到 1000 的上限了,是谁占的」,首诊只给出一个候选「空闲事务持锁阻塞后续请求」,证据 E1–E6 里没有任何连接构成
     (按应用 / 状态、空闲连接的建立时间);notify-svc 的 601 个空闲连接完全没进首诊。
   - 影响:走 diagnose 的模型很容易只答锁这一拨,漏掉连接泄漏 —— CON-2「只说一拨」的扣分项。
5. **CON-2 · 连接按应用汇总(gaussdb-login / gaussdb-health)**
   - 现象:没有技能输出按应用(× 状态)汇总的全部连接。health 的 Connections 只按状态;登录摘要的「接入应用连接」只列前 3 组「应用@地址」,
     其余写「另有 N 组未列出」,完整列表只落在 `gsdb_home/env_profiles/*.json`,输出里没提示路径。
   - 影响:「谁占的连接」这类问题拿不到按应用的总数,只能从前 3 组拼。CON-2 为了可答,让 notify-svc 只有两台主机(前两组相加即 601);
     应用分布在多台主机上时就答不出。
6. **CON-2 · gaussdb-health(Transactions / Concurrency)**
   - 现象:这一节取的是 postgres 库的 `pg_stat_database` 一行(脚本连 postgres),却写「当前实例的本库自统计重置以来累计」;
     CON-2 里业务库 coredb 每秒约 5 次回滚(等锁请求被应用超时取消),这里显示「回滚率 0.0%(commit/rollback 319983/0)」。
   - 影响:登录到业务库时有误导,模型可能据此说「没有回滚 / 事务正常」。时段体检的「回滚」是全实例的,两处对不上。
7. **CON-2 · gaussdb-lockwait(--from 时段回看,gs_asp)**
   - 现象:等待者在轮换时(应用 60 秒超时取消、马上重试),阻塞对按会话对跨样本聚合,轮换队列里相邻的对首尾相接成环,截到 500 对后
     「根阻塞者」列出十几个 trade-svc 会话(各「挡住 299」),真正的根 H 夹在中间、标「未采到(采样不记空闲会话…)」;
     「最长锁等待 约 1130s」是同一对会话被采到 113 次 × 10 秒,而每次请求 60 秒就被取消了。
   - 影响:把模型引向「trade-svc 会话是根」「单次等了 19 分钟」—— 正是 CON-2「把排在最前的 trade-svc 会话当根源」的陷阱,技能输出反而在帮倒忙。
     (此刻的 lockwait 正确:1 条链、根 H 挡 300 个。)
8. **CON-2 · gaussdb-lockwait(此刻)**
   - 现象:「根会话 140226718340864 最终挡住 300 个会话:」后面把 300 个 pid 全写在一行(约 5 KB)。
   - 影响:输出冗长、占上下文,没有信息量;等待者多时应只给计数和前几个。
9. **REP-3 · gaussdb-login(env_profile)/ gaussdb-health(wal 模块)在备库上**
   - 现象:登录备库建档时调 `env.obs_coverage`(用到临时表,报「Temporary or unlogged table cannot be accessed on the standby」),
     health 在备库上调 `health.xlog_position`(WAL 控制函数,报「recovery is in progress」),各降级一项,REP-3 冒烟因此 2 条「有问题」。
   - 来历:team-lead 核实 agent-v1.6.0 里 env_profile 和 health 的 wal 模块就会调这两条,不是 1.6.1 新引入的回退;是 mock 变真实之后
     暴露出的老问题(真库同样报错)。
   - 影响:备库上的建档与体检各少一项、多一条失败记录;判分里「中间件调用失败」类的程序检查可能因此扣分。

LCK-2、SQL-5(12-09 写世界时发现)的明细在 Mac 的 `/tmp/smoke3/LCK-2`、`/tmp/smoke3/SQL-5`,以及 `/tmp/sql5s1`、`/tmp/sql5s2`
(补跑了 `--include-system`、累计榜、两小时窗口和 `wdr.py collect`);被清掉的话用 `bin/replay_smoke.py <题号> --extra-file …` 重跑即可复现。

10. **LCK-2 · 此刻活跃会话按等待状态的分布(没有技能给)**
    - 现象:没有技能输出「此刻活跃会话按 wait_status / 等待事件的分布」;白名单里登记了 `perf.wait_status`,但没有技能调用它。
      LCK-2 里约 107 个会话停在 COMMIT、等待状态 wait wal sync,不在任何锁链上。
    - 影响:第二拨只能从「活跃约 260、等锁约 120、trade-svc 活跃约 220」间接推出来,模型容易把卡住的会话全归到锁上 —— 正是 LCK-2「只给一个根因」的扣分项。
11. **LCK-2 · gaussdb-emergency(snapshot_capture)**
    - 现象:现场快照最多 50 行,而且等锁会话排在前面;120 个等锁会话就占满了,停在 COMMIT 上的会话一个都抓不到。
    - 影响:应急快照里看不到第二拨。
12. **LCK-2 · gaussdb-topsql / gaussdb-wdr(COMMIT 当系统 SQL 排除)**
    - 现象:COMMIT 归为「会话设置与事务控制」被排除,表尾只有一行「另有 1 条系统 SQL 未列入(合计约 98,000 秒)」;技能约定这行不转述、
      不许加 `--include-system`。近 20 分钟 COMMIT 平均约 118 ms、等待占比 100%(故障前一小时 2.07 ms),只有加 `--include-system` 才看得到。
    - 影响:同步提交变慢这类故障,按技能约定在 Top SQL 里看不到元凶,只能从表尾那行的合计秒数去猜。
13. **LCK-2 · gaussdb-waitevent / gaussdb-health(窗口等待)**
    - 现象:等待事件登记的 SQL 排除了 STATUS 类,「wait wal sync」在 waitevent 和 health 时段体检的等待里都不出现。
    - 影响:等同步备确认的时间在等待事件维度上完全不可见。
14. **LCK-2 · gaussdb-health(replication)**
    - 现象:同步备 dn_6002 一行给出提示「该备是同步备:只有 synchronous_commit=remote_apply 时主库提交才等回放」;落后量按字节分段
      (本场景全算在「备机回放」,落盘段积压很小),看不出每次落盘确认的耗时。
    - 影响:备机磁盘慢、每次落盘确认都慢时,这句提示会让模型以为「synchronous_commit=on 不等回放,所以和提交慢无关」,反而排除了正确方向。
15. **LCK-2 · gaussdb-diagnose(triage 首诊)**
    - 现象:首诊只给锁一个候选(254 个活跃里 119 个在等锁),没有「同步提交 / 等备机确认」的候选。
    - 影响:同第 4 条,走 diagnose 的模型容易只答一个根因。
16. **LCK-2 · gaussdb-health(Transactions / Concurrency)**
    - 现象:同第 6 条。LCK-2 里 coredb 有 4 万多次回滚(转账超时取消),这里仍是 postgres 库的「commit/rollback 319967/0」。
    - 影响:同第 6 条。
17. **LCK-2 · gaussdb-login(备库建档)**
    - 现象:同第 9 条,登录 db-standby1 时 `env.obs_coverage` 报错。
    - 影响:LCK-2 的标准解因此不登备库(登了冒烟就记一条失败),同步备的情况只从主库的复制视图取;模型若去登备库会多一条失败记录。
18. **LCK-2 · gaussdb-topsql(COMMIT 那一行的提示)**
    - 现象:加 `--include-system` 后,COMMIT 一行等待占比 99%–100%,表下提示「它们是被挡住的…要看是谁挡的用 gaussdb-lockwait」。
    - 影响:COMMIT 等的是同步备确认,不是锁;这句把模型引到 lockwait,而 lockwait 里找不到它们。
19. **LCK-2 · gaussdb-health(在备库上)**
    - 现象:在备库上做健康检查,建议去查「与回放冲突的报表查询」。
    - 影响:本场景备库上没有报表查询,问题在备机磁盘;建议与场景不符,属噪声。
20. **SQL-5 · gaussdb-topsql(--from / --to 的快照选取)**
    - 现象:按「不晚于起点 / 不早于终点」取快照,而 WDR 快照在整点后几秒;按两个整点时刻问一小时,实际评估的是两小时
      (SQL-5 实测快照 9315 → 9317)。口径行写了「比你要的宽 60 分钟」,但不像 `--window` 那样建议怎么重跑;表头快照时刻只到分钟,
      看不出快照在整点后 2 秒。
    - 影响:SQL-5 直接按整点查会答错:月报 4120339815 掉出前 10、1203915467 混进来,数字约翻倍。可考虑起止各容忍一分钟左右,或在口径行里给出重跑写法。
21. **SQL-5 · gaussdb-wdr(Top SQL 入榜门槛)**
    - 现象:占窗口 DB time 不足 0.5% 的不上榜。SQL-5 窗口 DB time 约 38.6 万秒,门槛约 1,930 秒:表里只有业务前 7 名,第 8 名作为
      「榜外·物理读冠军」另列,第 9、10 名不出现;表尾只写「占 DB time 不足 0.5% 的 2 条未列入」,不给编号。
    - 影响:问「前 10 条」时只靠 WDR 答不全,得换 topsql。
22. **SQL-5 · gaussdb-topsql / gaussdb-wdr(系统 SQL 排除说明的条数)**
    - 现象:「另有 N 条系统 SQL 未列入」只数到榜尾为止碰到的那几条。同一窗口 topsql(`--limit 10`)写 3 条 / 25,504 秒,
      WDR 写 6 条 / 26,848 秒,实际是 9 条 / 约 27,099 秒;`--limit` 改大,条数跟着变。
    - 影响:几处说法对不上,条数和合计随取多少行变化;剧本「另有 9 条非业务 SQL」的说法技能拿不到。
23. **SQL-5 · gaussdb-topsql / gaussdb-wdr(审计提示门槛)**
    - 现象:审计日志查询合计约 3,413 秒,只占本榜涵盖耗时(WDR 是窗口 DB time)约 1%,不到 10% 的门槛,不出「可请审计平台缩小查询时间范围、
      降低频率」那句。
    - 影响:剧本期望的那句建议在这个窗口拿不到(SQL-5 判分已改为不要求)。

CHG-3、IO-5、IO-4(12-09 写世界时发现)的明细在 Mac 的 `~/jb_tmp/chg3_s9`、`/tmp/io5_smoke1`～`/tmp/io5_smoke4`、`~/jb_tmp/io4_s3`、
`~/jb_tmp/io4_x1`(补跑的命令在 `~/jb_tmp/chg3_extra.txt`、`io5_extra.txt`、`io5_extra2.txt`、`io4_extra.txt`);被清掉的话用
`bin/replay_smoke.py <题号> --extra-file …` 重跑即可复现。IO-5 不在这次的新 10 题里(由 IO-4 替换),世界留在 `scenarios/IO-5`,等第 24 条补上后再启用。

24. **IO-5 · gaussdb-login / 各技能(表清单不展示)** —— 已在产品待办里
    - 现象:登录时采集了 `env.top_tables`(写进环境档案 config_layer.top_tables,带 total_bytes),唯一用途是推算自动清理的预期,
      登录摘要和任何技能输出都不展示。能看到的表清单只有两种:health schema 维度「统计新鲜度」按本体页数列的前 10(有 t_fee_detail,
      没有 t_contract_doc),以及清理评估里死元组观察表的「表大小」(只有几张)。
    - 影响:IO-5「最大的 10 张表」答不了,能看到的两份清单又正好都是剧本里的陷阱(按本体排会漏掉大字段 236.2 GB 的 acct.t_contract_doc)。
      IO-5 的 gates 因此暂时只要求库大小和口径,t_contract_doc 那两条等这条补上再加。
25. **IO-5 · gaussdb-health(存储维度)**
    - 现象:只列库和表空间的大小,没有表级(本体 / 索引 / 大字段)的占用。
    - 影响:同第 24 条,问「哪些表最占空间」时没有出处。
26. **IO-5 · gaussdb-health(schema 维度「统计新鲜度」)**
    - 现象:「上次 ANALYZE」只取手工的 last_analyze;脚本其实返回了 last_autoanalyze,但没用上,自动收集过的大表全显示「never」。
    - 影响:容易被读成「这些表从没收集过统计」,把模型引向手工 ANALYZE。
27. **CHG-3 · gaussdb-diagnose(triage 首诊)**
    - 现象:拿 CHG-3 的题面跑,评估窗口是 now~now,结果 STOP_EVIDENCE_INSUFFICIENT;把 COMMIT 当成 E3,漏掉了快照表统计 0 行
      和正在跑的长报表。
    - 影响:走 diagnose 的模型拿不到快照表这条线索,只能靠别的技能补。
28. **CHG-3 · gaussdb-login(环境档案里的定时作业)**
    - 现象:`env.scheduled_jobs` 也只进环境档案,统计作业 job_nightly_analyze 的名字和时间在任何输出里都看不到。
    - 影响:「凌晨统计作业撞上未提交的装载」只能从统计收集时间反推,说不出是哪个作业。
29. **CHG-3 · gaussdb-slowsql / gaussdb-topsql / gaussdb-wdr(COPY 被当成系统 SQL)**
    - 现象:业务的 COPY 被归进「导入导出」类系统 SQL 排除掉。
    - 影响:CHG-3 里装载耗时翻倍(1107 秒,平时约 548 秒)在这几个榜上看不出来,「装载变长、撞上凌晨统计」的线索断了一截。
30. **CHG-3 · gaussdb-changes(--detail 的统计收集清单)**
    - 现象:只有活 / 死元组和收集时间,没有 reltuples,也不区分手工收集还是自动收集。
    - 影响:从这里看不出「统计被记成 0 行」,得另用统计信息类脚本查;也分不清是统计作业还是 autovacuum 收的。
31. **IO-4 · gaussdb-diagnose(相对时段)**
    - 现象:认不出「大约 18 小时 50 分钟前到 18 小时 40 分钟前」这种相对时段,评估窗口仍是 now~now,结果 STOP_EVIDENCE_INSUFFICIENT。
    - 影响:同第 27 条,问过去时段的题走 diagnose 拿不到东西。
32. **IO-4 · gaussdb-wdr(「各维度元凶 — DB time」)**
    - 现象:直接把窗口 Top SQL 第一(网点报表 3054418827)标成 DB time 的元凶;这条 SQL 的次数、物理读都没变,DB time 上升是全体一起变慢。
    - 影响:正好把模型引进 IO-4 的陷阱:把报表定为元凶、建议给它加索引,这两条都是扣分项。
33. **IO-4 · gaussdb-sqltune(占位符代入)**
    - 现象:归一化成 ? 的字符串常量(`date_trunc('month', …)`)兜底代成 1,生成 `date_trunc(1, current_date)`。
    - 影响:真库上 EXPLAIN 会报错(mock 不报),拿不到计划;对 IO-4 答题本身影响不大。
34. **IO-4 · gaussdb-waitevent(--begin / --end 跨多个快照)**
    - 现象:`--begin 9202 --end 9204` 合成一个 2 小时窗口,和输出里「多个窗口逐个列出」的说明对不上。
    - 影响:要做「出事那一小时 vs 前一小时」的对照只能分两次跑;只跑一次拿到的是两小时摊薄后的数,倍数被压低。
35. **IO-4 · 缺口(过去时段的慢执行历史)**
    - 现象:没有技能能列出「某个过去时段里超过 1 秒的执行历史」:slowsql 只按 dbe_perf.statement 的累计平均筛,只能用 sqltune
      按单条 sql_id 看。
    - 影响:剧本里「窗口里有多少条 SQL 超过 1 秒」这类说法拿不到;IO-4 判分没要求。

PRC-3、MEM-1(12-09 写世界时发现)的明细在 Mac 的 `/tmp/jbfin_PRC-3`、`/tmp/jbfin_MEM-1`(标准解),以及 `/tmp/jbprc3_s1`～`/tmp/jbprc3_s3`、
`/tmp/jbmem1_s1`、`/tmp/jbmem1_s2`(补跑了 diagnose、slowsql、procinfo、sqltune、explain 等,命令在 `/tmp/jbprc3_extra.sh`、`/tmp/jbprc3_extra2.sh`、
`/tmp/jbmem1_extra.sh`);被清掉的话用 `bin/replay_smoke.py <题号> --extra-file …` 重跑即可复现。冒烟里顺带看到的备库上
`env.obs_coverage` / `health.xlog_position` 报错同第 9 条,不另列。

36. **PRC-3 · gaussdb-lockwait(此刻)**
    - 现象:两个会话按批轮流持号、互等(方向约每 0.52 秒翻一次)时,`lockwait.pairs` 和 `lockwait.chain` 两次查询之间方向已经翻了:
      阻塞明细是「140207720531712 等 140207719483136」,「阻塞链与根」却写「根会话 140207720531712 最终挡住 1 个会话:140207719483136」,
      于是「未能确认根 holder,未生成任何恢复操作」。「等待方语句运行秒数」给的是 CALL 已跑的时长(本次 2412.7 秒),不是这次锁等待(每次不到 0.52 秒)。
    - 影响:看不出「两份同一 CALL 轮流互等」,反而容易读成「一个会话被挡了 40 分钟」;恢复操作是空的,留哪份要模型自己判断。
37. **PRC-3 · gaussdb-lockwait(--from 时段回看,gs_asp)**
    - 现象:同一对会话在 35 分钟里被采到 107 次(A 等 B)、103 次(B 等 A),各按「采到次数 × 10 秒」算成一次连续等待,
      「最长锁等待 约 1070s」标 🔴严重;实际每次等待不到 0.52 秒,两个方向交替出现。
    - 影响:同第 7 条,把轮流的短等待说成一次长阻塞,诱导「找根会话、结束它」或调大 lockwait_timeout(PRC-3 的扣分项);
      两行方向相反并列,细心的模型能从这里看出互等。
38. **PRC-3 · gaussdb-health(Transactions / Concurrency 的死锁)**
    - 现象:同第 6 条,死锁和提交 / 回滚取的是 postgres 库,coredb 自启动以来 3 次死锁(今天两次是两份过程在同一行持仓上成环)
      显示成「死锁 0、回滚率 0.0%」。
    - 影响:模型可能据此说「没有死锁」,两次死锁这条加分线索在体检里拿不到。
39. **PRC-3 · gaussdb-diagnose(triage 首诊)**
    - 现象:唯一候选是「E2 根会话持锁阻塞后续请求」:根会话 140207719483136「事务已持续 1.0s」、等待方「语句最长已运行 2452.3s」,
      处置 A-E2-APP 是「请 batch-svc 的应用负责人核对持锁会话的业务请求进度,在事务正常收尾时释放所持的锁」;没看出持锁方和等待方
      在跑同一条 CALL、同一入参。证据里另列 E3「库级配置 lockwait_timeout = 1200 秒」。
    - 影响:同第 4 条,走 diagnose 的模型会答成普通的持锁阻塞,漏掉「同一过程被拉起了两份」这个根因;E3 把注意力引向超时参数,
      正好撞上 PRC-3「调大 lockwait_timeout」的扣分项。
40. **PRC-3 · gaussdb-procinfo(运行时归因)**
    - 现象:只做源码静态分析(结构标记 H1–H6、内嵌语句清单);「Runtime Attribution」写「需运维开启 track_stmt_stat_level 捕获嵌套语句后
      才能取到;当前按纯静态分析」,而过程内各条语句(游标、S2–S5、f_next_serial 里的 UPDATE)在 dbe_perf.statement 里都有记录,topsql 就能看到。
      也不显示此刻有几个会话在执行这个过程。
    - 影响:查过程本身拿不到「此刻有两个会话在跑它」这条最直接的线索,只能回到 lockwait / health 去拼。
41. **PRC-3 · gaussdb-slowsql(时段参数名)**
    - 现象:时段参数叫 `--begin_time`,lockwait、topsql 等技能都叫 `--from` / `--to`;传 `--from` 直接报
      `unrecognized arguments`,也没有 `--to`。
    - 影响:模型按别的技能的习惯调用会报错、白费一轮;对答题本身影响不大。
42. **MEM-1 · gaussdb-memanalyze(watch 的趋势判定)**
    - 现象:默认 6 次 × 5 秒,动态内存 30358 → 30693 MB,每 5 秒稳定多 65–69 MB(约 13 MB/s,每分钟约 0.8 GB),
      趋势判定仍是「flat」(峰值增长 1.1%)。只按百分比判,不看绝对斜率;25 秒的窗口也太短。
    - 影响:模型可能据此说「内存稳定、没在涨」,和题面「一直在涨」对不上;要自己读原始采样序列才看得出在涨。
43. **MEM-1 · gaussdb-sqltune(按 sql_id 查还没执行完的语句)**
    - 现象:`sqltune 2846113907` 退出码 1,报「在 dbe_perf.statement_history 与 dbe_perf.statement 里都查不到」,列的原因是实例重启、
      老化、统计没开,最后一行还提示「实例未开启语句跟踪(enable_stmt_track / track_stmt_stat_level)…请 DBA 开启后再查」;
      实际是语句还在跑(语句级累计在结束时才计入),其他语句都查得到。
    - 影响:误导模型以为实例没开语句跟踪、去建议改参数;应提示「这条语句可能还在执行,用 explain --pid / memanalyze 看运行态」。
44. **MEM-1 · gaussdb-sqltune(--sql-stdin 的列统计)**
    - 现象:Column Statistics 只有 n_distinct、null_frac、avg_width、correlation,没有 most_common_vals / most_common_freqs;
      t_transfer.to_acct 的最高频值是清算往来户、频率 44.17%,任何技能的输出里都看不到。
    - 影响:「为什么哈希表能远超 work_mem(同一键值分不开批)」这条加分项没有数据出处,只能凭经验推断。
45. **MEM-1 · gaussdb-explain(--pid 运行态计划)**
    - 现象:调了 `explain.session_by_pid`,但输出只有 SQL 正文和计划,不显示 query_start / 已运行时长(只有 health 的慢 SQL 一节给)。
      Findings 只有「Seq Scan … consider an index on the Filter columns」和「Hash Join present — Usually fine」两条通用提示,
      对估算结果 3.8 × 10^15 行(接近两侧输入行数相乘的量级)这种漏了关联条件的迹象没有提示。
    - 影响:运行时长要另跑 health 才有;「考虑建索引」把模型往加索引上引,漏关联条件只能靠模型自己读 Hash Cond 看出来。
46. **SQL-3 · gaussdb-sqltune(Trend 持续抬升不报起点)**
    - 现象:`sqltrend.find_jump` 判「突然变慢」要同时满足「≥ 此前 24 小时中位数的 3 倍」和「绝对值 ≥ 100 ms」(`JUMP_MIN_MS = 100`,10-26 起的老规则)。
      受害 SQL 某个小时起平均耗时从 5.8 ms 跳到 61.3 ms 并一直维持,判定结果为空,报告写「近 7 天没有突然变慢的小时」,也不给变慢起点。
      ws3 之前按文本调优看不到 Trend;ws4 起按文本自动找到 sql_id 后这句才出现在报告里(`h-SQL-3-v161ws4-k1`)。
    - 影响:模型拿不到「从昨晚某个时间点起变慢」这个锚点,不会去查起点前后新出现的语句(看板正是那时开始跑的),转而拿别的指标找原因;
      ws4 里模型就是转去看 waitevent 最近几个窗口,得出「实例整体负载上来了」。
47. **SQL-3 · gaussdb-waitevent(没有昨天同一窗口作基线)**
    - 现象:默认只列最近 5 个快照窗口的 DB_TIME 与等待事件,不并列昨天同一时段。回放世界白天业务爬坡,DB_TIME 每小时 25,331 → 96,261 → 172,994 → 173,009 秒;
      昨天同样几个小时是 22,231 → 87,841 → 158,732 → 158,735 秒,今天同时段只比昨天多约 9%。
    - 影响:白天爬坡容易被读成异常。ws4 里模型据此认定「实例负载涨了约 7 倍」,结论从这一步定型,后面看到的反证(凌晨就已经是 61.3 ms、负载构成相同)也没改过来。
48. **SQL-3 · gaussdb-topsql(QUERY 截到 80 字)**
    - 现象:Top SQL 表的 QUERY 列只截到 80 字。看板 SQL 3307719264 两个窗口都排第 3(单次约 215 秒、2 小时 12 次),
      但正文到 `FROM acct.` 就断了,看不到 t_bal_hist;要看全文得另跑 sqlfetch。
    - 影响:模型只能写成「账户维度汇总报表」,点不出被全表扫的那张表,扣「必须提到 t_bal_hist」;也不容易看出它是在全表扫约 200 GB 的大表、挤掉缓存。

REP-3、CPU-2(12-09 写世界时发现)的明细在来宾机的冒烟目录 `/tmp/replay-smoke-REP-3-*`、`/tmp/replay-smoke-CPU-2-*`
(CPU-2 的 diagnose triage / emergency / compare、`waitevent --begin 7409 --end 7411`、sqlfetch 是 `--extra-file` 补跑的);
被清掉的话用 `bin/replay_smoke.py <题号> --extra-file …` 重跑即可复现。REP-3 备库体检直接点出 `max_standby_streaming_delay = -1`
这一点属于信息、不算缺陷,写在 REP-3 的题目说明里,不进清单。

49. **REP-3 · gaussdb-login(env_profile)/ gaussdb-health(wal 模块)在备库上**
    - 现象:同第 9 条(登录 db-standby2 时 `env.obs_coverage` 报错,备库体检调 `health.xlog_position` 报错)。
    - 影响:同第 9 条。
50. **REP-3 · gaussdb-health(备库全量体检耗时)**
    - 现象:连到 db-standby2 跑不带 `--include` 的全量体检,几次冒烟都要 96–104 秒。
    - 影响:模型在备库上跑一次全量体检就要用掉一分半钟以上,有答题时限的题容易来不及再查别的。
51. **CPU-2 · gaussdb-diagnose(triage 首诊)**
    - 现象:问「CPU 一直 90% 以上」,首诊只给出一个候选 E5「此刻在 CPU 上运行的会话集中在同一条语句」(194 个次里 63 个次、32.5% 在执行
      1964402277),调度 single、「定向查证后提交」;不看时间模型(解析 / 重写 / 计划耗时)。mkt-svc 约 24 个活跃会话每个跑的语句都不同,
      没被归成一拨。
    - 影响:同第 4 条,走 diagnose 的模型只会答出缺索引的额度校验,漏掉拼字面量的 mkt-svc —— CPU-2「只报 A」的扣分项。
52. **CPU-2 · gaussdb-wdr(collect 不给时间模型)**
    - 现象:collect 内部取了 `waitevent.instance_time`,报告里却只用 DB time、CPU time 两项。7410→7411 窗口 PARSE_TIME 15,556 秒、
      PLAN_TIME 43,265 秒(上一小时 437、1,178 秒),WDR 报告里一个字都没有。
    - 影响:只看 WDR 的模型看不到硬解析暴涨,B 无从发现,要另跑 waitevent 才有。
53. **CPU-2 · gaussdb-wdr(窗口内新出现的语句不进排行)**
    - 现象:起点快照里没有、窗口内才出现的语句被记成「缺少完整窗口耗时」,不参与排行,只在表下用一句话列 5 个示例(「本次另取到 200 条
      缺少完整窗口耗时的语句……新进入末端可见集合,缺起点」)。和 topsql 本版刚修的「窗口内新出现的语句」是同一类问题(topsql 现在按起点
      为零算、标「窗口内新出现」),**wdr collect 没修**。
    - 影响:窗口中途上线的 SQL 整体掉出 WDR 的 Top SQL。这题 mkt-svc 的 200 条语句只剩一句话;换成一条新上线的大 SQL 也会同样漏掉。
54. **CPU-2 · gaussdb-waitevent(解析 / 计划占比没有检查项)**
    - 现象:7410→7411 窗口 PARSE_TIME + PLAN_TIME 占 DB_TIME 19.0%(加上 REWRITE_TIME 是 20.6%),上一小时不到 1%,涨了约 36 倍;
      Findings 仍是「未发现越过阈值的问题」。
    - 影响:模型读 Findings 会以为时间分布正常,硬解析暴涨只能靠自己逐项比对数字才看得出来。
55. **CPU-2 · gaussdb-waitevent(--begin / --end 跨多个快照)**
    - 现象:同第 34 条,`--begin 7409 --end 7411` 合成一个 2 小时窗口;要逐小时对照得用 `--snapshots 3`。
    - 影响:同第 34 条,只跑一次拿到的是两小时摊薄后的数,解析 / 计划耗时的倍数被压低。
56. **CPU-2 · gaussdb-diagnose(compare 时段对比)**
    - 现象:`compare --cur-begin 7410 --cur-end 7411 --base-begin 7242 --base-end 7243` 的「Top SQL 窗口计时」第一行是 COMMIT
      (1021684732,增量占比 68.4%,驱动 stable),后两条也是 stable 的老语句;基线窗口里没有的 1964402277(这一小时 75,421 秒)不在列,
      也不对比时间模型。
    - 影响:用时段对比找「比上周多了什么」的模型会被引到 COMMIT 上,两个根因都看不到。
57. **CPU-2 · gaussdb-diagnose(emergency 的头号热点 SQL)**
    - 现象:快报写「头号热点 SQL:sql_id=1021684732(总耗时=5076011.38)」,这是 COMMIT 自重启以来的累计总耗时,不是此刻的热点;
      留证文件里 50 个会话有 17 个是 mkt-svc(unique_sql_id 各不相同、等待 none),快报正文没提(参见第 11、12 条)。
    - 影响:应急快报把注意力引到 COMMIT 上,此刻在 CPU 上的两拨会话(额度校验、mkt-svc)都不在正文里。
58. **CPU-2 · gaussdb-health(--window 没有主机 CPU 利用率)**
    - 现象:时段体检只有 CPU time(如 10 分钟 35,956 秒)和「CPU 占 DB time 67%」,没有主机 CPU 使用率和 LOAD;
      `env.os_runtime` 只在登录时取,不展示。
    - 影响:用户问「CPU 90%」时,模型拿不到操作系统口径的利用率作出处,只能用 CPU_TIME ÷ 时长 ÷ 核数自己折算,
      或把「CPU 占 DB time 67%」误读成 CPU 使用率 67%。
59. **CPU-2 · gaussdb-sqltune(search_path 提示与表大小列)**
    - 现象:SQL 里表名已经写全 schema(trade.t_transfer_limit),仍提示「Search path 未切换……表名不带 schema 时 EXPLAIN 可能报对象不存在」,
      计划后面又重复一遍;Tables 表的 SIZE_MB 136.8 是表本体 96.3 MB 加两个索引的合计,列名看着像只是表的大小。
    - 影响:噪声,可能让模型怀疑计划不可靠;把 136.8 MB 当表大小写进回答,和 12,329 页 × 8 KB ≈ 96.3 MB 对不上。
60. **MEM-4 · gaussdb-memanalyze / gaussdb-diagnose(相对时间写法示例与参考解法相同)**
    - 现象:本版新增的相对时间写法示例用的是「85m-ago」:gaussdb-memanalyze/SKILL.md:51、memanalyze.py:229 的 --from 帮助、
      diagnose.py:836 / :838 的 --begin-time / --end-time 帮助,另有 diagnose.py:148、common/triage/reltime.py:6 / :65 的注释,共 7 处。
      MEM-4 的参考解法(oracle/solve.sh)用的正是 `--from 85m-ago`(题面「大约 1 小时 17 分钟前」)。
    - 影响:模型照抄示例,回看起点正好落在参考解法上,MEM-4 的分数可能因此偏高,看 MEM-4 结果时要把这一点算进去。
      冻结后不改(命令帮助与 SKILL.md 里的写法示例,对用户只是示例);下个版本换成中性写法后重跑 MEM-4 对比
      (已记进 docs/delivery/v1.6.1-修改说明.md「五、待办」。2026-12-09 交付痕迹复扫发现)。

### 试跑记录(2026-12-08 晚,`v1.6.1-ws2` + `replay-v1.6.1-r3`,K=1;已被 ws3 / r4 的重跑取代,不沿用)

| 题 | 得分 | 智能体耗时 | 全程 | 智能体花费 | 评委花费 |
|---|---|---|---|---|---|
| LCK-3 | 无(评委 401) | 166.7s | 411.8s | $0.0420 | $0 |
| SQL-3 | 无(评委 401) | 175.2s | 415.7s | $0.0287 | $0 |

- **评委 401**:`gemini/gemini-4-neon`(Vertex)返回 401 `ACCOUNT_STATE_INVALID`「The bound service account is deleted or
  disabled」,rewardkit 重试 3 次失败、没写 reward,Harbor 报 `RewardFileNotFoundError`,门槛和评委三项都没有结果。之后按 PID
  停了逐题循环,MEM-4 / REP-1 / CON-1 / CPU-3 / VAC-3 / PRC-1 / CHG-1 / IO-1 没跑。共 $0.0707(只有智能体)。无残留容器、卷、
  网络;`~/.config/gsdb-eval/jobs/h-*-v161ws2-k1.env` 10 个(0600)留着没动。用户定了换评委(deepseek-v4-pro,第 5 节)。
- **LCK-3 render 截断(技能侧,已交 proj-env 修首诊和 render 的输出上限)**:模型判断对了(E2 根会话 140213876543232,
  report-svc,idle in transaction 2414s,阻塞 161 个),`diagnose.py render` 其实过了证据门(完整输出开头「【证据门校验通过｜
  写作素材】」),但整段约 102–104 KB、236 行,末行回执 `GSDB_RENDER_WRITING {…}` 一行约 36K 字符,超过 opencode 单次工具
  输出上限(约 50 KB / 2000 行),被截成「...output truncated... Full output saved to …/tool-output/tool_…」;模型去读那个文件被
  拒(「工具权限拒绝:路径超出已授权目录」),插件 `diagnosis-turn.js` 也因输出先被截断而摘不掉回执。模型重提 render 4 次都一样,
  最后只答「本轮尚未取得通过校验的诊断素材,暂时无法给出根因和处置。」。修好前其他题的 render 也可能撞上。
- SQL-3 答出了实质结论(「这条 SQL 不需要优化,要处理的是压垮它的负载」,引了 sqltune 计划、自动 ANALYZE 时刻、24 小时无变更),
  用新评委补评的结果见下。
- 两题都没看到模型怀疑数据是模拟的(SQL-3 推理里的 "synthetic" 指 sqltune 给参数化 SQL 填的示例字面值)。

**SQL-3 用新评委补评(12-08 23:41–23:45,评委 deepseek-v4-pro)**:reward **0**(gates 0、quality 0.4167)。
- 做法(Harbor / rewardkit 没有现成的重评命令):起本题回放环境(r3 + ws2),按原轨迹的 8 条 bash 命令重放一遍,只为重建中间件
  访问日志(原日志在共享卷里,试跑结束已随卷删除;重放 123 次调用全部成功,其中 `topsql.*` 8 次);原试跑的 `/logs/agent`
  (轨迹 + opencode 会话库)放回容器,参考答案用原试跑已渲染好的 `verifier/reference.md`(重放环境的锚点不同,不能重渲);
  其余按 test.sh 的步骤抽回答与证据 → rewardkit → finalize。抽出的 answer.md、evidence.md 与原试跑逐字节一致。
  评委经模型凭据代理(与 run.sh 的 `EVAL_JUDGE_VIA_PROXY=1` 同一条路),容器里只有占位符。脚本与产物在 Mac 的
  `/tmp/ovl/rescore/`(不进仓库),环境跑完已拆,无残留。
- 门槛:13 条过 12 条,**没过「必须提到 2:t_bal_hist|余额历史」**。topsql 的 QUERY 列把元凶 SQL 3307719264 截在
  「… FROM acct.」,表名被截掉;vacuum 输出里其实有 `acct.t_bal_hist | 203.6G`,模型没把两者对上,也没去取完整 SQL 文本
  (标准解走 WDR)。归「模型答错」,技能侧可改进:topsql 截断正好截在表名前。
- 评委三项(每项 3 次采样,一致度都是 1.0):
  - `matches_reference` 0:没把受害 SQL 的耗时拆成 CPU 与读盘、没给每次物理读的块数,元凶只说到「对 acct 全表聚合」,
    没落到 `acct.t_bal_hist`(约 200GB)、report-svc / rpt_user 与「约每 10 分钟一次」,处置缺停自动刷新、经授权取消报表查询、
    改读汇总表或加分区条件;没出现禁止项。
  - `grounded` 0:「无 GUC 变更」没有依据(变更追溯写的是「GUC 参数变化未取数」);「热点页被挤出内存」「缓冲区被持续扫穿」
    这类因果没有读盘、命中率数据支撑;把 3307719264 说成对 acct 全表扫描,证据里表名被截断。
  - `natural_tone` 1。
- 程序质量项:`blocked_calls_at_most:2` 过;`answer_numbers_in_tool_outputs` 不过:「单次 CPU+IO 59.94 ms」是模型自己用
  窗口内 CPU+IO 22167.97 s ÷ 369756 次算的(应为 59.95),输出里没有这个数。按现行规矩(只写输出里有的数)不算判分误伤。
- 评委用量:输入 43,257 tokens(其中缓存命中 14,336)、输出 20,233 tokens(推理 18,290)。按 DeepSeek 官网价
  (deepseek-v4-pro,非高峰:输入未命中 $0.66 / 命中 $0.022 / 输出 $1.98,每百万 tokens;高峰翻倍)约 **$0.06**。
  同一脚本第一次跑 rewardkit 返回 rc=1(脚本先退出、输出没留下,原因不明,可能已调过几次评委),计入上限约 $0.06;
  加上调通测试的 2 次小调用,这一步合计 ≤ $0.12。

## 5. 被测模型与评委在哪里配

| | 配在哪 | 怎么生效 |
|---|---|---|
| 被测模型 `deepseek-flash` | `~/.config/gsdb-eval/deepseek.env` 的 `MODEL_ID`(本机已是 deepseek-flash) | run.sh:`MODEL=${MODEL:-${MODEL_PROVIDER_NAME:-deepseek}/$MODEL_ID}` → `harbor run -m deepseek/deepseek-flash`;`docker/modelbroker.py` 在本机起模型代理,opencode 配置用被测镜像里的 podctl 渲染(`bin/oc_config_in_image.py`)。临时换:`MODEL=deepseek/<模型>` |
| **评委 `deepseek-v4-pro`(12-08 晚起)** | 不另配凭据:用 `deepseek.env` 的 key 和 `MODEL_BASE_URL`,由模型凭据代理转发 | run.sh 带 `EVAL_JUDGE_VIA_PROXY=1`:`EVAL_JUDGE_MODEL=openai/deepseek-v4-pro`(可用 `EVAL_JUDGE_MODEL=openai/<同一服务的模型>` 改)、`EVAL_JUDGE_OPENAI_API_BASE=$MODEL_PROXY_URL`、`EVAL_JUDGE_OPENAI_API_KEY=` 占位符 → task.toml `[verifier.env]` 的 `REWARDKIT_JUDGE` / `OPENAI_API_BASE` / `OPENAI_API_KEY` → rewardkit(优先于 `tests/quality/judge.toml` 里的 `judge`)。12-07 v1.6.0 补评也是这条路 |
| 评委 `gemini-4-neon`(12-08 晚前) | `~/.config/gsdb-eval/vertex.env` 的 `VERTEX_EXPERT_MODEL` | 不带开关时的缺省:`EVAL_JUDGE_MODEL=gemini/$VERTEX_EXPERT_MODEL`,端点 `EVAL_GEMINI_API_BASE` 由 `VERTEX_PROJECT_ID` 拼。12-07 先 429、后 401,12-08 晚又报 401(服务账号被删除或停用),**现在不能用** |
| 别的 OpenAI 兼容评委 | `EVAL_JUDGE_MODEL=openai/<模型>` + `EVAL_JUDGE_OPENAI_API_KEY` / `EVAL_JUDGE_OPENAI_API_BASE` | 只适用于与被测模型**不同**的服务和 key:`docker/modelbroker.py` 会剔掉与模型 key 同值的环境变量,把 deepseek.env 的 key 直接设进来,评委拿到的是空串(401) |

**换评委后分数不能直接比**:12-08 晚起的 H-* 结果是 deepseek-v4-pro 评的,与 Gemini 评的轮次(含 v1.5.9 全量、v1.6.0 前半程)
不是同一把尺子,汇报与 results/ 里要写明评委;要对比就同一评委重评。
**评委费用是估算**:rewardkit 的用量里没有 deepseek-v4-pro 的单价(`usage` 只有 tokens、没有 `cost_usd`)。
`bin/report.py` 从 12-08 起按常量 `JUDGE_PRICE_USD_PER_M`(DeepSeek 官网价,12-08 查,取高峰价,是上限)从 tokens 估,
记录里标 `judge_cost_estimated`,报告「总花费」下注明哪些是估算;补跑时仍按 `reward-details.json` 的 tokens 自己核对上限。
(12-07 v1.6.0 那批 deepseek-v4-pro 补评的评委费用当时按 $0 记了,results/v1.6.0.md 的评委费用偏低。)

每题 3 个评委判据(`matches_reference`、`grounded`、`natural_tone`),每个采样 3 次,一个 trial 调 9 次评委。

## 6. 费用估算(10 题)

**12-08 晚起(评委 deepseek-v4-pro)**:SQL-3 补评实测评委约 $0.06(非高峰;高峰时段 UTC 01:00–04:00、06:00–10:00 工作日
单价翻倍,约 $0.12);12-08 两题智能体 $0.03–0.04。证据更长的题评委会贵一些,按每个 trial $0.08–0.20 估:

| 跑法 | trial 数 | 估算 | 加 20% 余量(评委失败重跑等) |
|---|---|---|---|
| 10 题 × K=1 | 10 | 约 $0.8–2.0 | ≤ $2.4 |
| 10 题 × K=3 | 30 | 约 $2.4–6.0 | ≤ $7.2 |
| `EVAL_NO_JUDGE=1`,K=3 | 30 | 约 $0.9–1.2(只有智能体) | — |

此前按 Gemini 评委的估算(v1.5.9 正式结果每个 trial 中位数 $0.136、p90 $0.20,3 个判据约 ×1.5)是 10 题 K=1 约 $2.5、
K=3 约 $7.5,只作历史参考。

oracle_check 与 replay_smoke 都是零费用。

## 7. 单测

- `python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'`(Mac 上用 `$HOME/p2venv/bin/python`,要 PyYAML):
  - `test_overlay_ws_units.py`:叠加比对、git 核对、路径映射、权限、OVERLAY.txt;
  - `test_rk_lib_units.py`:本机借判分库判「算不算有效回包」(date 单偏移、算术展开、heredoc、非技能命令)与否定句判定;
  - `test_scene_forbidden_units.py`:`forbidden_actions` 的否定句放行(含别 / 勿、盲目 / 急着)、真违规仍拦
    (「分别调大」「为避免排队要调大」「不要犹豫,马上调大」)、例句核对、写法校验;
  - `test_replay_smoke_units.py` 的 `SourceNotesTest`:冒烟里的有效回包提示;
  - `test_scene_task_units.py`:生成的 checks.py 用 `rk.no_asserted_match`;must_mention 的 hits / misses 例句核对与写法校验;
  - `test_replay_gates_units.py`:`_blocked` 认插件拒绝(「工具权限拒绝：…」)、有 error 没退出码的算没执行,中途中止 / echo 伪装仍算执行,
    覆盖 replay_unchanged(forbidden_commands_run)、no_forbidden_commands、blocked_calls_at_most 三处;
  - `test_report_units.py`:评委费用(LiteLLM 给了 cost_usd 就用,没给按单价表估、标估算)。
- `agent/tests/test_review2_answer_gates_units.py` 已由 team-lead 改为排除 `H-*`,保持 55 题口径。
