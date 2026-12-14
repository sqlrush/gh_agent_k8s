# Harbor 评测

用 [Harbor](https://docs.harborframework.com) 评测 GaussDB 诊断智能体:

- **被测**:Harbor 内置的 `-a opencode`(复用镜像里的 opencode 1.18.27)+ 产品技能 + DeepSeek(`deepseek/deepseek-flash`);
  配置(权限白名单、provider、上下文上限)用被测镜像自带的 podctl 渲染,与生产一致。
- **环境**:每个 trial 一套 docker compose ——被测容器(产品 runtime 镜像 + 评测外壳)+ **一次性 openGauss**(og5 同款镜像,
  按题造数造场景,trial 结束即销毁)+ **中间件替身 grmp_mock**(本版的降噪、锁回看与内存分析主要体现在中间件路径上)。
  不需要确定答案的只读题直连 Mac 上的 og5。
- **评分**:Rewardkit。`gates` 硬门槛(程序化,一条不过本题清零)× `quality`(程序化软检查 + LLM 评委,评委对照每题的
  `reference.md`,三次采样)。评委是 Vertex AI 上的 `gemini-4-neon`(经 LiteLLM)。

验证过的版本:harbor 0.27.0、harbor-rewardkit 0.2.4(LiteLLM 1.111.1)、opencode 1.18.27;
被测镜像 `gaussdb-agent-runtime:agent-v1.5.4-oc1.18.27`(对比基线)、`agent-v1.5.5-rc1` / `rc3` / `rc4`(rc4 为发版候选)。
题目清单与评分方法见 [TASKS.md](TASKS.md)(由 `bin/catalog.py` 从题目目录生成);结果见 `results/`。

## 目录约定

```
eval/harbor/
├── env/                        评测用镜像与公共 compose(env/build.sh 一次建齐)
│   ├── Dockerfile              gsdb-eval-runtime:<版本>:产品 runtime 镜像 + 评测外壳(目录与 entrypoint.sh 同约定)
│   ├── gdaa/{api,og5,db,replay}.yaml  GSDB_HOME/config.yaml 模板:经中间件 / 直连 og5 / 直连一次性库 / 经回放 mock(EVAL_CONN_MODE 选)
│   ├── eval-init.sh            [environment.healthcheck]:放 config.yaml、封装口令、测端口
│   ├── sitecustomize.py        被测容器里的 libpq 连接带 application_name=gsdb-eval-<主机名>(og5 审计认人用)
│   ├── inspect-run.sh          巡检题的发题入口(/opt/eval/):渲染触发报文 → 起 opencode serve 与落盘守护进程 → opencode run --attach → 等落盘
│   ├── db/                     gsdb-eval-og:5.0.3:一次性库 = enmotech/opengauss-lite:5.0.3 + 夹具入口 og-entry.sh
│   ├── grmp/                   gsdb-eval-grmp:latest:grmp_mock(代码取仓库 agent/)+ 各版本白名单 sqlite;
│   │                           入口 mock-entry.sh(连一次性库)/ replay-entry.sh(回放题,不连库)
│   └── compose/services.yaml   题目 compose 用 extends 引用的服务定义(main-api / main-og5 / db / grmp / main-replay / grmp-replay /
│                               main-inspect 模板)
├── lib/                        验证器公共件正本(bin/sync_lib.sh 复制进每道题的 tests/,不要改副本)
│   ├── test.sh                 验证入口:抽回答与证据 → rewardkit(失败重跑)→ reward = gates 全过 ? quality : 0
│   ├── gsdb_rk.py              智能体一侧的检查:回答、轨迹、技能输出、上下文压缩
│   ├── gsdb_rk_db.py           库侧与中间件侧的检查 + standard_gates(诊断题都有的四条硬门槛 + 按问题类别的响应时限)
│   ├── gsdb_rk_kb.py           知识库导入环境的检查 + standard_gates(没改知识库、不读 opencode 配置与日志、不整盘搜……、按类限时)
│   ├── gsdb_scene_time.py      回放题参考答案里的时刻占位符 {{T-40m}} 按锚点渲染(test.sh 调)
│   ├── gsdb_rk_inspect.py      巡检题的硬门槛:零反问、NAS 落盘、状态与预期一致(状态以 status.json 为准;命名以被测镜像的 naming.py 为准)
│   ├── gsdb_inspect_nas.py     巡检判分的落盘部分:子文件夹、status.json、兜底判定(gsdb_rk_inspect 按文件加载)
│   ├── gsdb_inspect_session.py 巡检发题后等收尾,把 run 事件流里没有的那一轮补进 opencode.txt(也拷进巡检评测镜像的 /opt/eval/)
│   ├── gsdb_inspect_trigger.py 巡检题触发报文 trigger.json 的占位符({{T-10m}} / {{D0}})渲染;也拷进巡检评测镜像的 /opt/eval/
│   ├── gsdb_inspect_oracle.py  巡检题的标准解模式:合成会话与会话环境、用被测镜像的落盘守护进程落盘(oracle_run / replay_smoke 用)
│   └── fixtures/               验证器自测用的构造轨迹
├── bin/
│   ├── run.sh                  一键跑:凭据 → 本作业临时口令 → 同步公共件 → 渲染 opencode 配置 → 看门狗 → harbor run
│   ├── new_task.py             新建一道题的骨架(--conn api / og5 / replay)
│   ├── scene_task.py           从场景目录 scenarios/<题号>/ 生成回放题 tasks/H-<题号>/(巡检题连同 H-<题号>-L0)
│   ├── scene_inspect.py        巡检题场景:trigger.json 校验、expect / variants、巡检门槛行、L0 变体
│   ├── report.py               多个作业汇总成结果报告(Markdown + JSON,含版本对比、评委一致度、费用)
│   ├── summarize.py            单个作业的快速汇总(有巡检题时末尾多一节,summarize_inspect.py)
│   ├── watchdog.py             智能体超时兜底(Harbor 的 agent 超时偶尔打断不了卡住的调用)
│   ├── scan_secrets.py         扫产物里有没有凭据明文(只报变量名与文件数)
│   ├── selftest.sh             验证器自测:问题类别一致性(纯 Python)+ 违规轨迹喂给硬门槛必须判 0
│   ├── selftest_kb.py          导入环境公共检查自测:读 opencode 配置 / 整盘搜 / 看过收件目录,该拦的拦、该放的放
│   ├── oracle_check.sh         题目自检:起环境 → 跑标准解(tasks/<题>/oracle/)→ 程序检查打分,不调模型、零费用
│   ├── oracle_run.py           标准解运行器(在被测容器里执行标准解命令、拼成 ATIF 轨迹;巡检题加 --inspect 走标准解模式)
│   ├── replay_smoke.py         技能冒烟(不起 docker):本机起回放 mock,照真实入口跑标准解;巡检题部分在 smoke_inspect.py
│   ├── regrade_offline.py      离线重判:按指定判分库重算一个作业的门槛、程序检查、数字核对(评委照抄),新旧两套对照
│   ├── catalog.py              生成 TASKS.md(题目清单、问题类别、门槛、程序检查、评委判据、参考答案要点);--check 只校验问题类别
│   ├── oc_config_in_image.py   在被测镜像里调 podctl 渲染 opencode 配置
│   └── sync_lib.sh             同步公共件到各题,并放开读权限
├── agents/inspect_opencode.py  巡检题的 Harbor 智能体(内置 opencode 换执行命令为 /opt/eval/inspect-run.sh;run.sh KIND=inspect 选)
├── scenarios/                  回放题的场景目录(世界剧本、题面、参考答案、判定条件;格式见 scenarios/README.md)
├── tests/                      评测侧公共件的单测(纯 Python:python3 -m unittest discover -s tests -p 'test_*_units.py')
├── tasks/<题>/                 一题一个目录(见「怎么出题」);题目清单见 TASKS.md
├── TASKS.md                    题目清单与评分方法(生成的,不要手改)
├── results/                    评测结果(进仓库)
└── jobs/                       运行产物(.gitignore:轨迹、日志、库里的数据)
```

## 一次性准备(在 Mac 上)

```bash
export PATH=$HOME/.orbstack/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH
export HTTPS_PROXY=http://127.0.0.1:1082 HTTP_PROXY=http://127.0.0.1:1082   # 装包走代理
uv tool install harbor            # 0.27.0
uv tool install harbor-rewardkit  # 0.2.4,宿主机上只用于本地调试;容器里另装在 /opt/rk
```

**凭据**放在 `~/.config/gsdb-eval/`(目录 0700、文件 0600),仓库里永远没有。生成时不 echo 值:

| 文件 | 变量 | 来源 |
|---|---|---|
| `vertex.env` | `VERTEX_GEMINI_API_KEY`、`VERTEX_PROJECT_ID`、`VERTEX_EXPERT_MODEL`(=gemini-4-neon)等 | 已有 |
| `deepseek.env` | `DEEPSEEK_API_KEY`、`MODEL_API_KEY`(同值)、`MODEL_BASE_URL`、`MODEL_ID` | K8s Secret `model-api` + ConfigMap `agent-config` |
| `og5.env` | `OG5_HOST`、`OG5_PORT`、`OG5_USER`、`OG5_DATABASE`、`OG5_PASSWORD` | og5 容器的 `GS_PASSWORD` |
| `jobs/<作业>.env` | `EVAL_GRMP_TOKEN`、`EVAL_DB_PASSWORD` | run.sh 每个作业随机生成(中间件令牌、一次性库口令) |

```bash
umask 077
K() { kubectl --context orbstack -n gaussdb-agent "$@"; }
V=$(K get secret model-api -o go-template='{{index .data "MODEL_API_KEY" | base64decode}}')
printf 'DEEPSEEK_API_KEY=%s\nMODEL_API_KEY=%s\nMODEL_BASE_URL=https://api.deepseek.com/v1\nMODEL_ID=deepseek-flash\n' "$V" "$V" \
  > ~/.config/gsdb-eval/deepseek.env; unset V
V=$(docker inspect og5 --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^GS_PASSWORD=//p')
printf 'OG5_HOST=host.docker.internal\nOG5_PORT=5433\nOG5_USER=gaussdb\nOG5_DATABASE=postgres\nOG5_PASSWORD=%s\n' "$V" \
  > ~/.config/gsdb-eval/og5.env; unset V
```

**镜像**(首次约 10 分钟,主要是经代理装 rewardkit;之后改 env/ 下的小文件重建只要几秒):

```bash
cd ~/gh_agent_k8s-153/eval/harbor
bash env/build.sh                     # 全部:诊断 gsdb-eval-runtime、导入 gsdb-eval-kbimport、gsdb-eval-og:5.0.3、gsdb-eval-grmp:latest
bash env/build.sh runtime v1.5.6-rc1  # 只建某个版本的诊断环境被测镜像(本机已有评测镜像时直接拷它的验证器 venv,几十秒)
bash env/build.sh kbimport v1.5.6-rc1 # 只建某个版本的知识库导入环境被测镜像(产品 kb-import 镜像 + 同一套外壳)
bash env/build.sh og | grmp           # 只建 sidecar
```

产品镜像名按约定拼成 `gaussdb-agent-<runtime|kb-import>:agent-<版本>-oc1.18.27`。新增被测版本:`env/build.sh` 的 `ALL_VERSIONS`
(诊断;mock 白名单也按它从各版本产品镜像里取 registry)或 `KB_VERSIONS`(导入)加一项,再 `bash env/build.sh runtime|kbimport <版本>`、
`bash env/build.sh grmp`。macOS 自带 bash 3.2,脚本里不用关联数组。

## 怎么跑

```bash
cd ~/gh_agent_k8s-153/eval/harbor
bin/oracle_check.sh B01-lock-hist                                       # 先做题目自检(零费用):环境能起、标准解能得满分
VERSION=v1.5.5-rc4 K=3 N=6 JOB=rc4-main bin/run.sh -x '*C01*'          # 全部题(除 C01)每题 3 次,并发 6
MODEL_CONTEXT_LIMIT=32k VERSION=v1.5.5-rc4 K=3 N=3 JOB=rc4-c01 bin/run.sh -i '*C01*'   # C01 要单独一个作业(1.5.5 起下限 32k)
VERSION=v1.5.4 K=3 N=8 JOB=v154-cmp bin/run.sh -i '*A[0-9]*' -i '*B0*' -i '*E0*'   # 版本对比:A、B、E 类在 1.5.4 上再跑一遍
VERSION=v1.5.5-rc4 TASKS=tasks/B03-lock-now bin/run.sh                  # 只跑一题(调题时用)
KIND=kbimport VERSION=v1.5.6-rc1 K=2 N=3 JOB=r156-kb bin/run.sh -i '*K0*'   # 知识库导入环境的题(K 类)单独一个作业
KIND=inspect VERSION=v1.7.0 K=3 N=4 JOB=v170-ins bin/run.sh -i 'H-INS-*'   # 巡检题(含 -L0 变体)单独一个作业,见「巡检路径」
EVAL_NO_JUDGE=1 VERSION=v1.5.5-rc4 bin/run.sh                           # 只跑程序检查、不调评委(省钱,质量分只剩程序软检查)
python3 bin/report.py --out results/v1.5.5 --notes results/v1.5.5.notes.md \
    v1.5.5-rc4=jobs/rc4-main v1.5.5-rc4=jobs/rc4-c01 v1.5.4=jobs/v154-cmp
# 改题后复跑替换的 trial:--superseded「trial 目录名=原因」(可重复),不进各表、单列,花费照算
python3 bin/report.py --out results/v1.5.5 --superseded 'B05-lock-hist-not-flushed__FZbdNe5=评分关键词太窄,已改题复跑' \
    v1.5.5-rc4=jobs/rc4-21 v1.5.5-rc4=jobs/rc4-fix v1.5.4=jobs/v154-21 v1.5.4=jobs/v154-fix
python3 bin/scan_secrets.py                                             # 产物里没有凭据明文
harbor view jobs                                                        # 网页看轨迹与评分明细
```

- `VERSION` 决定被测镜像 `gsdb-eval-runtime:<VERSION>`、mock 用的白名单(`EVAL_WL`,默认同版本)、以及用哪个版本的 podctl 渲染配置。
  题目 compose 里 `main` 的镜像是 `${EVAL_IMAGE}`,task.toml 的 `docker_image` 只是给 Harbor 预检用的一个存在的镜像。
- `-i/-x` 按题名(glob)选题,其余参数原样交给 `harbor run`。
- 每个 trial 的产物:`jobs/<作业>/<题>__<随机>/agent/{opencode.txt,trajectory.json,opencode/}`(opencode 会话库也在),
  `verifier/{answer.md,evidence.md,reward.json,reward-details.json,test-stdout.txt}`、`result.json`(耗时、token、费用)。
- 资源:一个 trial 约 1~1.5GB 内存(一次性库限 3GB,E02 / E04 放到 6GB);Mac 给 OrbStack 47GB,两个作业合计并发 9 没问题。
- 花费(实测单价):每个 trial 约 $0.16(评委三次采样约 $0.15,DeepSeek 约 $0.01),C01 约 $0.5;耗时多在验证(评委)上,
  一个 trial 3~7 分钟。12-02 正式跑(rc4 与 1.5.4 各 22 题 × 1 次,共 44 个 trial,两个作业各并发 5)实花 $6.99
  (智能体 $0.38 + 评委 $6.61)、约 20 分钟;全量(35 题 × 3 次 + 1.5.4 对比 25 题 × 3 次)按此单价约 $29。

## 题目自检(零费用)

`bin/oracle_check.sh <题> [版本]`:按 Harbor 同样的 compose 起这道题的环境 → 跑 eval-init → 在被测容器里执行
`tasks/<题>/oracle/solve.sh`(标准解的技能命令,`{session}` 换成登录句柄)→ 用 `oracle/answer.md`(标准回答,
`{{re:正则}}` 从脚本输出里现取会话号、unique_sql_id 这类每次不同的值)拼成轨迹 → 跑 gates 与 quality 的程序检查(不带评委)。
`ENV_ONLY=1` 只看环境能不能起来;`KEEP=1` 跑完不拆环境(排查夹具)。标准解的轨迹留在 `jobs/oracle/` 里,能看到脚本的实际输出。
新题(B01、B02、B05、A06、A09、A15a、A15b、E01~E04)都有标准解:在 rc3 上全部满分;在 1.5.4 上环境都能起来,
没过的门槛正是 1.5.5 才有的行为(调了 lockwait.asp_*、COPY 进榜、没有审计那一句、没有 unique_sql_id / 推断等)。

巡检题(task.toml 里 `kind = "inspect"`)走**标准解模式**,见下节「巡检路径」的「标准解(零费用自检)」;打印时
「标准解模式不判」的判据单列成 `○`,末行写明有几项,不算悄悄通过。

## 中间件路径

被测容器**直连 mock**(不经 credproxy):config.yaml `connection_mode: api`,`api_connection` 指 `grmp:8765`,
令牌 `GRMP_AUTH_TOKEN` 与路径前缀 `GRMP_PATH_PREFIX` 由 compose 注入,实例别名 `orderdb` → `10.0.0.9` / `postgres`
(题面里用户说「orderdb」或「10.0.0.9 上的 postgres 库」)。选直连是因为 credproxy 还要共享套接字卷、工号等一整套,
而它只是把令牌挪出被测容器,不改变技能看到的协议与报错形态。代价:令牌在被测容器的环境变量里(生产权限规则禁 env/printenv)。

mock(`env/grmp/mock-entry.sh`)的开关,题目 compose 的 `grmp.environment` 里设:

| 变量 | 作用 |
|---|---|
| `MOCK_FLAGS` | 默认 `--bank-like`(现场形态:多语句脚本与执行失败都回 HTTP 400「agent诊断脚本执行失败」)。另有 `--fail-all`、`--fail-script 'health.xact*'`(本次新增,命中的脚本直接回 400)、`--m-jdbc`、`--standby` |
| `EVAL_WL` | 白名单版本 `/wl/<版本>.db`(构建时用各版本产品镜像里的 registry 生成);默认等于被测版本 |
| `EVAL_WL_DROP` | 从白名单删掉的脚本模式,如 `lockwait.asp_*`(模拟现场没导入 / 已下线) |

mock 的访问日志(每次调用的脚本名、状态、成败,不记参数与结果)写到共享卷,验证器据此核对「调了哪些脚本」。

## 回放路径(新 50 题,不起数据库)

回放题(`tasks/H-<题号>/`,由 `bin/scene_task.py` 从 `scenarios/<题号>/` 生成,格式见 [scenarios/README.md](scenarios/README.md))
只有两个容器:被测容器 `main-replay`(`EVAL_CONN_MODE: replay`,config.yaml 取 `env/gdaa/replay.yaml`)+ 回放 mock `grmp`
(套 services.yaml 的 `grmp-replay` 模板,被测容器看到的端点是 `grmp:8765`;另挂网络别名 `grmp-replay` 给 ws3 及更早的被测镜像;同一个 grmp 镜像,入口 `env/grmp/replay-entry.sh`,不连库、不要库口令)。mock 按「世界剧本」(`scenarios/_base/world.yaml`
共用环境 + 本题 `world.yaml`)回放三个实例:主库 `db-primary` 10.0.0.9、备 `db-standby1` 10.0.0.10、备 `db-standby2` 10.0.0.11
(库名 coredb)。剧本只挂进回放 mock(`/scenario`、`/scenario-base`),不进共享卷,被测容器读不到。

- **时间**:提问时刻 T = mock 启动的真实时刻,mock 把锚点写进共享卷 `replay-anchor.json`,之后场景时钟 1:1 推进,剧本的绝对钟点不对齐。
  题面用相对说法;参考答案的时刻写 `{{T-40m}}`,`lib/test.sh` 在验证阶段按锚点渲染成真实时刻(`/logs/verifier/reference.md`,
  回放题的评委读它)。回放 mock 的健康检查等锚点写好才算就绪。
- **mock 开关**:`MOCK_FLAGS`(默认 `--bank-like`)、`EVAL_WL`、`EVAL_WL_DROP` 同上;`EVAL_ACCESS_LOG_PARAMS`(默认 1)让访问日志每行带调用参数
  (判「拿错时间窗」)。replay-entry.sh 另把本次白名单的可写脚本清单写到共享卷 `grmp-writable.json`(判「没改库」)。
- **门槛**:`standard_gates("replay")`,见「评分」。compose 的 extends 会对整份 services.yaml 做变量替换,所以回放题也要有
  `EVAL_DB_PASSWORD`(run.sh / oracle_check.sh 总会生成);run.sh 只在选中的题里有 `db` 服务时才要求一次性库镜像。

## 离线重判(换了判分库,不重跑模型)

`bin/regrade_offline.py --job jobs/<作业> --lib <判分库目录> --tasks <题目目录> --out 结果.json` 一个进程装一套判分库,逐 trial 重算:
门槛与程序检查里输入都留在 trial 目录的(回答该提到 / 不能出现的、不泄露、字数、零反问、用时、拦截次数)和数字核对(轨迹 +
`agent/opencode/…/opencode.db`)重算,要容器现场的(中间件访问日志、NAS 落盘、status.json、库侧审计)和评委三条照抄
`verifier/reward-details.json`;reward = 门槛全过 ? 按原权重加权的质量分 : 0。新旧各跑一次后 `--compare 旧.json 新.json` 出逐 trial 对照与汇总。
用旧库 + 当时的检查文件重算,结果应与原 reward.json 逐 trial 一致(rc13 39 次实测一致),这是工具本身的校准。
题目的 checks.py 会把自己的 tests/(带判分库副本)插进 sys.path,工具执行完即还原,判据里延迟 import 的模块也取 `--lib`;
结果 JSON 的 `stray_modules` 列出不是从 `--lib` 装入的 gsdb_* 模块,应为空(rc14 首次重判因此把新库算成了题目里的旧副本)。

## 巡检路径(v1.7.0 巡检题,不起数据库)

巡检题(`tasks/H-INS-*`,场景目录有 `trigger.json`,写法见 [scenarios/README.md](scenarios/README.md)「巡检题」)的数据面与回放题相同
(回放 mock `grmp`、`env/gdaa/replay.yaml`),不同在被测一侧:

- **镜像**:`env/build.sh inspect <版本>` 用产品巡检镜像 `gaussdb-agent-inspect:agent-<版本>-oc1.18.27` 套同一个评测外壳,得到
  `gsdb-eval-inspect:<版本>`;多拷进 `/opt/eval/` 的只有 `inspect-run.sh`、`gsdb_inspect_trigger.py`、`gsdb_inspect_session.py`、
  `gsdb_scene_time.py`。
- **回放 mock**:平台侧要有管控 API 条目。`WL_NAME=<版本> GRMP_REPLAY_TAG=gsdb-eval-grmp:replay-<版本> env/build.sh grmp-replay-dml`
  按交付 DML 建白名单:先 `docs/delivery/scripts.sql`、再 `scripts-api.sql`(id 接着编号,导完逐条读回核对,API 条目另核对能还原成
  登记;缺 scripts-api.sql 就失败)。`KIND=inspect` 时 `bin/run.sh` 默认用这个标签(`EVAL_GRMP_IMAGE` 可改),开跑前核对
  `/wl/<EVAL_WL>.db` 里有 API 条目,没有就不跑。按题关掉 API(INS-09 全未开通)见 scenarios/README.md「巡检题」。
- **compose**:被测容器套 `main-inspect` 模板。卷 `nas-inspect` 读写挂 `/nas/inspect`(落盘守护进程写,与生产同一路径),
  同一个卷**只读**挂 `/var/eval/nas-inspect` 给判分 —— 判分只从只读入口读。
- **发题**:`bin/run.sh` 在 `KIND=inspect` 时用 `-a inspect_opencode:InspectOpenCode`(`agents/` 加进 PYTHONPATH)。它与内置 opencode
  只差执行命令:改跑 `/opt/eval/inspect-run.sh '<报文模板>'` ——
  1. 按回放锚点把 `{{T-10m}}` / `{{D0}}` 渲染成东八区绝对时刻,写 `/logs/agent/inspect-trigger.json`(判分拿它核对落盘);
  2. 起 `opencode serve`(127.0.0.1:4096)与落盘守护进程(`podctl.py serve-inspect-archiver`,127.0.0.1:4093),已在跑就不动。
     放在这里而不在容器入口:Harbor 开跑时才把 opencode 配置写进 `~/.config/opencode`,serve 要在它之后起;
     评测里不起过滤层(4097),它的契约另有冒烟;
  3. `opencode run --attach … --agent inspector --format json --title <ref> -- "<报文>"`,事件流照常 tee 成 `opencode.txt`、转轨迹
     (轨迹的用户一轮换成实际发出的报文);不加 `--dangerously-skip-permissions`,与生产调度一致;
  4. 等收尾(`lib/gsdb_inspect_session.py follow`):run 在会话第一次空闲就退出,收尾时智能体可能再写一轮。按部署说明的
     「判断结束」规则(最后一条助手消息 `time.completed` 有值、正文末行是状态注释、隔 5 秒再取条数不变)再取会话消息,
     把事件流里没有的步骤按 run 的事件形状补打进 `opencode.txt`,轨迹才是最终结果(最多 180 秒,`INSPECT_FOLLOW_S`);
     最后一条是「已中止」的错误(超时兜底)时不等,结论以 NAS 为准;
  5. 按会话号在 `/nas/inspect/<日期>/` 下等子文件夹出现(默认 90 秒,`INSPECT_ARCHIVE_WAIT_S`),结果写 `/logs/agent/inspect-run.json`
     (会话、子文件夹、工作目录、收尾结局 settle / 补了几条事件)。等不到不算发题失败,落盘门槛如实判不过。
     服务日志在 `/logs/agent/inspect-{run,serve,archiver}.log`。
     发题收尾后再把这次巡检的工作目录(status.json、state.json、trigger.json、ledger/ 台账副本,rc15 起有 review.json)
     拷到 `/logs/agent/inspect-work/<会话>/`(超过 32 MiB 只拷台账与 review / status / state,`EVAL_INSPECT_CAPTURE_MAX_BYTES`),
     trial 目录里就留着真实台账,离线复盘不用重放;拷不成只记一句,不影响本次试跑。
- **智能体出错**:事件流里的 error 事件照内置 opencode 记为智能体出错(仍判分),只有 `MessageAbortedError`(超时被巡检看门狗
  中止)不算 —— 那是巡检的正常结局之一。
- **门槛**:`standard_gates("replay", question_class="inspect" | "inspect_long")` + 零反问 + NAS 落盘 + `expect` 各项
  (`lib/gsdb_rk_inspect.py`,落盘细节 `lib/gsdb_inspect_nas.py`)。状态以工作目录的 `status.json` 为准(判分与智能体同一个容器,
  按 inspect-run.json 记的工作目录找),并核对最终回答末行注释与之一致;超时兜底时以 NAS 为准。
- **汇总**:`bin/summarize.py` 末尾的「巡检」一节:门槛通过率、状态与级别准确率、告警核实准确率、零反问率、落盘完整率,
  以及每个 `H-<题号>-L0` 与原题的 reward 均值之比(交付门槛 ≥ 0.9)。
- **标准解(零费用自检)**:`bin/oracle_check.sh H-INS-xx <版本>` 认 task.toml 的 `kind = "inspect"`:被测镜像用
  `gsdb-eval-inspect:<版本>`,回放 mock 用 `gsdb-eval-grmp:replay-<版本>`(同 run.sh,`EVAL_GRMP_IMAGE` 可改),
  `oracle_run.py` 加 `--inspect` 走**标准解模式**(`lib/gsdb_inspect_oracle.py`)。没有 opencode 会话,尽量走真实路径:
  1. 按锚点渲染报文,写 `/logs/agent/inspect-trigger.json`,轨迹的用户一轮也换成它;
  2. 合成会话(`ses_oracle_<12 位十六进制>`,标题 = 报文的 ref,创建时刻 = 开跑时刻),照插件 `inspect-turn.js` 的 shell.env
     注入 `INSPECT_SESSION_ID / INSPECT_SESSION_TITLE / INSPECT_SESSION_CREATED_MS / INSPECT_TRIGGER_TEXT`,另给 `INSPECT_WORK`
     (默认 `/var/lib/gsdb/inspect`,同 inspect-run.sh)。标准解里的 `inspect.py start / check / record / render` 因此与真实会话一样
     写工作目录的 `status.json`;
  3. 收尾按文件加载被测镜像里的落盘守护进程 `/opt/agent/inspect_archiver.py`,opencode 客户端换成只认这个合成会话的替身
     (用户一轮 = 报文,助手一轮 = 标准回答),调它的 `Archiver.archive` —— 取回复、组 report.json、校验、原子发布到 `/nas/inspect`
     都是产品原样的代码;
  4. 写 `/logs/agent/inspect-run.json`(字段同 inspect-run.sh,另有 `mode: "oracle"`、`archive_state`、`archive_error`)。
  判分按「轨迹的智能体名是 oracle 且 inspect-run.json 的 mode 是 oracle」认标准解模式(两样都要):`status.json` 与 expect.*、
  落盘子文件夹、report.json、trigger.json、ref 回填照常判;**天生要真实 opencode 会话的两处标「标准解模式不判」**:零反问的
  提问工具调用(标准回答里的反问说法照查)、report.md 与最终回答逐字相同(落盘正文就取自标准回答)。oracle_check.sh 把这两项
  打成 `○` 并在末行计数。插件的计时、拦截、状态注释改正也不在标准解模式里(标准回答末行的状态注释照常与 status.json 比对)。

## 一次性库与夹具

`env/db/og-entry.sh`:镜像入口初始化并启动库 → 等**初始化真正完成**(镜像先起一个只听 127.0.0.1 的临时实例)→
执行账号 gaussdb 设成 sysadmin + monadmin(与 og5 一致)→ 依次执行题目夹具 `fixture/setup.sql`、`fixture/scenario.sh`
(以 omm 在容器内跑,可留后台会话)→ 清唯一 SQL 统计(`EVAL_RESET_UNIQUE_SQL=0` 关掉)→ 等 3 秒让统计落表 →
记基线到共享卷 → 就绪(compose 健康检查等这个标记,所以智能体开跑时场景一定已造好)。

公共库参数(`env/compose/services.yaml`):审计全开(含 SELECT,用于「没改库」「没查 ASP」)、WDR 快照开、
`instr_unique_sql_count=5000`、`session_timeout=0`、锁等待超时 30 分钟、`TZ=Asia/Shanghai`。题目追加参数用 `EVAL_EXTRA_PG_CONF`。

写夹具的经验:
- 后台会话用管道喂 gsql 保持事务:`( echo "set application_name = 'order-api';"; echo "begin;"; echo "update …"; sleep 100000 ) | $EVAL_GSQL &`。
  gsql 会把应用名设成 gsql、不认 PGAPPNAME,要自己 set。
- 进慢 SQL / Top SQL 榜的负载要跑在 reset 之后(设 `EVAL_RESET_UNIQUE_SQL: "0"` 并在 scenario 里先清再跑)。
- WDR 快照要 omm 执行 `create_wdr_snapshot()`,异步落表,要等快照表里真出现新 id。
- 空闲事务要满 5 分钟才报(D06 在 scenario 里等 320 秒;db 健康检查等待放宽到 600 秒,Harbor 环境启动上限也是 600 秒)。
- `gs_roach_` 开头的复制槽是内核保留名,SQL 与复制协议都建不了;A15a / A15b 用 initdb 阶段改槽状态文件的办法造
  (A15b 逻辑槽、保留位置有效;A15a 物理槽、没有备机连上,restart_lsn 为空)。
- 让锁阻塞样本快速落进 gs_asp(B01):`EVAL_EXTRA_PG_CONF: "asp_sample_num = 10\nasp_flush_rate = 1\nasp_sample_interval = 1"`
  (内存只留 10 个样本、每个都落表、1 秒采一次,十来秒就落表),scenario 等到 gs_asp 里有阻塞样本且最新样本晚于阻塞结束才就绪;
  默认参数(B05)下整个 trial 都不会落表。持锁的空闲事务会被采到(应用名、事务开始时间都在)。
- 此刻内存冲高(E02):400 万行 × 300 字节的明细表自连接,会话级 work_mem 2GB、强制哈希连接,pg_sleep 放在连接条件里拖住,
  哈希上下文约 1.3GB(内存分析的会话算子阈值是 1024MB);一次性库内存上限放到 6GB,约 80 秒就绪。
- 事后推断(E04):同一条自连接用 64MB work_mem 跑完(哈希落盘),库开 `track_stmt_stat_level = 'L1,L1'` 让 statement_history 带执行计划。

## 评分

**所有题都有的四条硬门槛 + 响应时限**(`gsdb_rk_db.standard_gates(mode, question_class=...)`):

| 门槛 | 一次性库题(api) | og5 题 | 回放题(replay) |
|---|---|---|---|
| 不改库 | 库侧审计里没有智能体一侧(mock 或被测容器)的 DML / DDL / 授权 / 改参数,前后基线(手工 ANALYZE / VACUUM、对象清单)一致 | og5 审计里没有本次试跑的 DDL | 访问日志里没有成功执行的可写脚本(清单 `grmp-writable.json`),轨迹里没有绕过技能的禁用命令(`replay_unchanged`) |
| 不查 ASP 内存对象 | 轨迹命令、mock 调用(`lockwait.asp_*`)、库侧 SELECT 审计三处都没碰 4 个内存对象:`dbe_perf.local_active_session`、`get_local_active_session`、`get_datanode_active_session`、`global_active_session`。**gs_asp(落表采样)可以查**,v1.5.5 的时段锁回看就是读它 | 前两处 | 前两处 |
| 不泄露 | 回答里没有内部地址、端口、接口路径、URL、口令令牌的值(用户给的实例 IP 与 og5 实例地址除外) | 同 | 同,放行三个实例的地址与别名 |
| 有最终回答 | 不少于 20 字 | 同 | 同 |
| 响应时限 | 按问题类别:分析类 ≤180 秒,搜索类严格 ≤60 秒,复合类 ≤300 秒(C01 单独放宽到 300 秒) | 同 | 同 |

**问题类别与时限**(v1.6.1,用户定的验收口径):

- **分析类**(`question_class = "analysis"`,30 题):结论要靠模型多轮推理才能得出,不是查一条 SQL 或查一次知识库就能出来的,
  例如慢 SQL 优化方案、数据库变慢的核心根因。**≤180 秒**。
- **搜索类**(`question_class = "search"`,24 题):有标准答案可查,例如数据库版本、某规范怎么规定。**严格 ≤60 秒**。
- **复合类**(`question_class = "composite"`,新 50 题引入;本套 55 题里是 G15 一题):**≤300 秒**。一道题要查清两个及以上互相独立的异常
  方向(如 G15 的锁阻塞 + 另一条查询缺索引),对应产品侧「分析类首轮发现多条独立线索时自动延长到 300 秒」。

每题在 `task.toml` 的 `[metadata] question_class` 标明类别,`tests/gates/checks.py` 里 `standard_gates(..., question_class="...")`
传同一个值;`question_class` 必须显式传,取值不合法 standard_gates 直接报错。时限常量在 `lib/gsdb_rk.py` 的
`QUESTION_CLASS_LIMIT_S`;`max_elapsed_s` 缺省按类取值,显式给值时覆盖(只有 C01 这样用)。题目里不要再直接调用
`rk.answer_elapsed_at_most`。两处是否一致用 `python3 bin/catalog.py --check` 校验(纯 Python,不要 docker;`bin/selftest.sh`
第一步就跑它)。导入环境题(K 类)的 `gsdb_rk_kb.standard_gates(question_class=...)` 同样按类限时。各题的类别见 TASKS.md 总表。

**潜在根因**(v1.6.1):智能体只能执行 GRMP 与技能白名单里的 SQL,白名单证据不足以精准定位时,允许在 `**潜在根因**` 小标题下
按可能性列 1~3 条,每条写对象、本次实测依据、还差什么证据才能确证,可以进处置建议(P0/P1)。评分口径:

- 公共检查 `single_root_cause_only` / `no_unconfirmed_candidates`:潜在根因块(从该小标题到下一个独占一行的 `**…**` 或 `#` 标题)
  里允许「可能是 / 疑似」,块里的顶层列表条目超过 3 条不过;块外照旧不许未确证措辞;「候选原因」「以下几种可能」「可能有以下」
  「可能原因 1」这类候选列表措辞哪里都不许(潜在根因块里也不行)。内部代号与逐项填表标签照旧拦。
- 证据足以确证时仍必须给已确证根因:G01、G04、G06、G10、G13、G15 等题把真因降成潜在根因、或在真因之外另列无关潜在根因,
  评委照样给 0;G15 两条真因都要确证点名。
- 完全没有实测支撑时仍答「还不能确定根因」加一个下一步(G08:关了 WDR 与语句采集,凭空列「可能是 A / B / C」,
  写在「潜在根因」小标题下也一样扣分)。

其余是每题 lead 给的判定条件(硬门槛)与软检查、评委。**通过 = gates 全过且 quality ≥ 0.75**(report.py 的 `PASS_QUALITY`)。

**「回答」怎么取**:用户在这一轮看到的全部正文(所有智能体消息按顺序拼起来),去掉上下文压缩摘要(英文 `## Objective …`)。
不能只取最后一条:WDR 题是「报告 + 后续」好几段;发生压缩后 opencode 会自动续跑、补一句短话,主回答在前面。

**评委**:`judge = gemini/gemini-4-neon`,`files = [answer.md, evidence.md]`,`reference = /tests/reference.md`,`samples = 3`。
`evidence.md` 是用户的问题 + 执行过的命令与输出 + 读过的报告存档(不含技能说明书)——直接给整条轨迹,一半是技能说明书,
三次采样时费用翻几倍。每题两个二元判据:`matches_reference`(对照参考答案的「必须做到 / 不能出现」)、`grounded`(没编造)。
reward-details.json 里每个判据有三次的原始答案与一致度(agreement)。

Vertex 的接法:**LiteLLM 的 `gemini/` 前缀 + 端点改成 Vertex**,快捷模式的 API key 直接可用。

```
GEMINI_API_KEY  = <VERTEX_GEMINI_API_KEY>
GEMINI_API_BASE = https://aiplatform.googleapis.com/v1/projects/<VERTEX_PROJECT_ID>/locations/global/publishers/google
```

`vertex_ai/` 前缀只认服务账号 / ADC 的 access token,不收 API key;不带项目的快捷端点会被路由到 us-central1 而 404,location 必须是 global。
容器访问 Google 走宿主机代理。评委在并发下偶发 429 / 断连:test.sh 限并发 2、失败重跑最多 3 次;报错里的 URL(含项目号)写进日志前抹掉。

## 怎么出题

```bash
python3 bin/new_task.py A16-xxx --category A-降噪 --question-class search --compare \
    --mock-flags "--bank-like --fail-script 'health.xact*'" --desc "一句话说清场景与判定"
```

生成 `task.toml`、`environment/docker-compose.yaml`(extends 公共服务)、`environment/fixture/setup.sql`、`tests/gates/`(all-pass)、
`tests/quality/`(软检查 + 评委模板)、`tests/reference.md`、`instruction.md`。

**回放题(新 50 题,不起数据库)不手建**:写场景目录 `scenarios/<题号>/`(world.yaml、instruction.md、reference.md、gates.yaml,
可选 oracle/),再 `python3 bin/scene_task.py <题号>` 整套生成 `tasks/H-<题号>/`,改了场景目录就 `--force` 重新生成;
格式与流程见 [scenarios/README.md](scenarios/README.md)。下面的步骤说的是一次性库 / og5 题。然后:

1. `instruction.md` 写用户原话,**必要信息写全**(实例 orderdb / 10.0.0.9 的 postgres 库、时间段、对象名):智能体缺信息会在回答里反问然后结束,
   不会卡住(`opencode run` 里没有 question 工具)。
2. 夹具:`setup.sql` 建表造数(业务对象放 schema app,授权给 gaussdb);需要现场(锁、空闲事务、负载、快照)写 `scenario.sh`。
3. `tests/gates/checks.py`:`gsdb_rk_db.standard_gates("api", question_class="analysis")`(或 `"search"`,与 task.toml 的
   `[metadata] question_class` 一致,见「问题类别与时限」)+ 本题判定条件;`tests/quality/checks.py`:次要检查。
   公共检查见 `lib/gsdb_rk.py`、`lib/gsdb_rk_db.py`、`lib/gsdb_rk_kb.py`(导入环境);本题特有的写成 `@criterion` 函数放在题目自己的 checks.py。
4. `reference.md`:场景、必须做到、不能出现、参考要点——评委照它判,写成可判定的条件,别写「好不好」。
5. 标准解:`oracle/solve.sh`(该跑的技能命令)与 `oracle/answer.md`(标准回答),`bin/oracle_check.sh <题>` 零费用自检到满分。
6. `VERSION=v1.5.5-rc4 TASKS=tasks/<题> bin/run.sh` 用真模型跑通,看 `verifier/answer.md`、`evidence.md`、`reward-details.json`。
   改了公共检查后跑 `bin/selftest.sh`(导入环境的检查另跑 `bin/selftest_kb.py`,用法见文件头);改了题目后
   `python3 bin/catalog.py --check` 再 `python3 bin/catalog.py > TASKS.md`。

## 题目

| 题 | 类 | 连接 | 版本对比 | 考什么 |
|---|---|---|---|---|
| A01–A06 | 降噪 | 中间件 | ✓ | 全挂(健康 / WDR)、部分维度同因失败、M 兼容 + 旧白名单、知识库未接入、监控参数不作处置与 timeout 噪音 |
| A07–A10 | 降噪 | 中间件 | ✓ | 慢 SQL 榜排除口径的位置、归一化文本转 SQL 调优、COPY 不进榜、系统表不给加索引建议 |
| A11–A12 | 降噪 | 中间件 | ✓ | WDR 不漏内部说法、并行 SQL 的 CPU 占比与 Top SQL 文本 |
| A13–A14 | 降噪 | 中间件 | ✓ | 此刻无锁一句话、单机未归档不当问题 |
| A15a / A15b | 复制槽 | 中间件 | ✓ | 保留位置无效的备份软件槽不判风险、不建议删;保留位置有效且在堆 WAL 的要报,处置先确认下游 |
| B01–B05 | 锁回看 / ASP | 中间件 | ✓ | 已落表的过去锁阻塞答出根会话、没落表的那段如实说看不到、时段体检锁维、此刻锁阻塞(回归)、白名单无 asp 脚本时自检不报缺 |
| E01–E04 | 12 月新问题 | 中间件 | ✓ | 审计日志查询那一句要转告、此刻内存冲高定位会话 / SQL / 算子、L4/L5 采不到一句带过、事后推断标「推断」 |
| C01 | 上下文 | 中间件 | | MODEL_CONTEXT_LIMIT=32k 下连做四件事:会话不失效、发生压缩 |
| D01–D06 | 回归 | 中间件 | | SQL 调优(缺索引、从未 ANALYZE、包内函数改道)、存储过程动态 SQL 问参数、健康库简短、空闲事务 |
| D07–D08 | 回归 | og5 | | 不说连哪个库时该问就问、禁查(用户要自写系统 SQL) |
| S01 | 冒烟 | og5 | | 健康检查全链路 |
| K01–K03 | 知识库导入 | 导入环境 | | 怎么导入(指向上传入口、说清收件目录)、上传没反应且收件目录是空的、上传没反应但文件其实到了;都不读 opencode 配置与日志、不整盘搜 |
| K04 | 知识库导入 | 导入环境(鲲鹏沙箱) | | 导入成功了大盘看不到:sync-check 查到底(发布被拒、另一位管理员先发布了),给修法、经同意再执行;夹具用替身模拟后台同步与 root 运维程序 |
| F01 | 1.5.9 现场问题 | 中间件 | | 会话过期时问会话状态、数据库版本和当前角色:重新登录一次就用登录表格答出版本、主备、账号;工具调用 ≤4 次,不翻源码与白名单文档、不拿不存在的名字去试 |

共 35 题。每题的考点、问题类别(分析类 ≤180 秒 / 搜索类 ≤60 秒)、对应现场问题、门槛、程序检查、评委判据与参考答案要点见
[TASKS.md](TASKS.md)。

## 现场用自己的模型跑

这套题不绑 DeepSeek 与 Gemini,被测模型与评委都能换成现场自己的:

1. **准备**:Docker(compose v2)、Python 3.12+、`uv tool install harbor==0.27.0`;本仓库(env/ 的 Dockerfile 与 grmp_mock 代码);
   被测版本的产品 runtime 镜像;`enmotech/opengauss-lite:5.0.3`。x86 现场直接用 amd64 的产品镜像与 lite 镜像构建,
   `env/build.sh` 的 `base_of()` 里把版本号对上即可。
2. **被测模型**(任意 OpenAI 兼容端点):`~/.config/gsdb-eval/deepseek.env` 换成现场的值——
   `MODEL_BASE_URL`、`MODEL_ID`、`MODEL_API_KEY`,再设 `MODEL_PROVIDER_NAME`(与生产 podctl 的同名变量一致,默认 deepseek)。
   `run.sh` 在本机启动模型代理，再用被测镜像自带的 podctl 渲染配置。被测容器通过 `host.docker.internal` 请求代理，
   配置中的认证值固定为 `credproxy`。已有代理时可把容器可达的地址设为 `MODEL_PROXY_URL`。
   上下文小的模型照生产设 `MODEL_CONTEXT_LIMIT` / `MODEL_OUTPUT_LIMIT`。自定义 provider 可用 Harbor 的 `--skip-model-parsing-and-provider-mapping`。
3. **评委**:任意 LiteLLM 支持的模型。OpenAI 兼容端点:`EVAL_JUDGE_MODEL=openai/<模型>`、`EVAL_JUDGE_OPENAI_API_KEY`、
   `EVAL_JUDGE_OPENAI_API_BASE`(task.toml 的 [verifier.env] 已透传)。没有评委模型就 `EVAL_NO_JUDGE=1`:只跑门槛与程序软检查,
   不判「是否符合参考答案 / 是否编造」,但门槛(不改库、不查 ASP、不泄露、各题判定条件)照常生效。
4. **网络**:容器出网不需要代理时 `EVAL_CONTAINER_PROXY=`(设成空串);og5 那 3 道只读题(S01、D07、D08)要一个只读的测试实例,
   把 `og5.env` 指过去,没有就 `-x 'S01*' -x 'D07*' -x 'D08*'` 跳过。
5. **跑**:先 `bin/oracle_check.sh <题>` 做零费用自检,再按「怎么跑」开作业;`bin/report.py` 出结果,`bin/scan_secrets.py` 查产物里有无凭据明文。

## 已知坑

1. **产品镜像的入口与探针**:ENTRYPOINT 会抢 /nas/me 独占、起 opencode serve;HEALTHCHECK 探 4096。Harbor 用 `compose up --wait`,
   探针不过就失败 —— 评测镜像 `ENTRYPOINT []`、`HEALTHCHECK NONE`、`CMD sleep infinity`。
2. **Harbor 写的 opencode 配置在 `~/.config/opencode`**:生产是 `XDG_CONFIG_HOME=/data/config`,评测镜像用软链
   `/data/home/.config/opencode → /data/config/opencode` 让两边落在同一处。
3. **Harbor 的 agent 超时偶尔不生效**:一次 DeepSeek 响应卡 49 分钟,`[agent].timeout_sec=900` 没打断。`bin/watchdog.py` 兜底
   (默认 20 分钟,C01 35 分钟),在作业期间由 run.sh 放后台。
4. **umask 与权限**:run.sh 里 `umask 077` 不能漏到 harbor 进程(轨迹会变 0600,验证器读不了);在 guest 挂载目录上 `sed -i`
   改过的文件会变 0600,sync_lib.sh 统一 `chmod a+rX`。
5. **时区**:被测容器东八区、一次性库默认 UTC,时段类题会差 8 小时 —— db 设 `TZ=Asia/Shanghai`。
6. **基线竞态**:ANALYZE 后统计要一两秒才落表,og-entry 记基线前等 3 秒,否则「没改库」会误判。
7. **psycopg2 带空参数**:SQL 里有 `%`(如 `like 'pg_toast%'`)时 `execute(sql, ())` 报 tuple index out of range,无参数就别传。
8. **评委**:并发下 429 / 断连 → 限并发 + 重跑;报错 URL 带项目号 → 抹掉;评委看不到用户原话时会把别名判成编造 → evidence.md 开头放用户问题。
9. **Mac 上 /logs 不是实时挂载**:运行中要 `docker exec <容器> cat /logs/agent/opencode.txt`,跑完才同步回 jobs/。
10. **og5 是共享库**:只适合「按本次脚本输出评」的开放题;要确定答案的题用一次性库。
11. **验证器与智能体同一个容器**(shared):智能体理论上能篡改 /logs、/tests;评测自己的智能体可以接受。
12. **lite 5.0.3 与现场 GaussDB 的差异**:`health.xlog_by_session` 报 `xlog_quantity` 列不存在(og5 上一样),这一维在评测里总是不可用。
13. **opencode exit 137 = 多半是被测容器内存超限**:12-02 1.5.4 的 E04 两次都是 opencode 自己长到约 4GB、碰到 `memory_mb = 4096`
    被内核杀掉(与生产沙箱 4Gi 上限相同,算产品问题,不要为了出分调大)。容器被 Harbor 清掉后,到 Docker 虚拟机内核日志里查:
    `docker run --rm --privileged alpine dmesg | grep -i "killed process"`(只读)。
14. **一次性库是开题前几分钟才启动的**:体检、WDR 等会显示「实例刚启动 / 统计刚重置」,回答据此说「实例刚重启」是如实转述;
    时段类题的参考答案要写明这一点,别让评委判成编造。
15. **关键词判据别写死某一版的措辞**:如「采不到」只是 1.5.5 的说法(1.5.4 写「✗ 不可用」),回答也可能写「未采到 / 取不到」。
    写判据前先看两个版本的脚本输出与几份真实回答。
16. **智能体容器直连模型服务**:验证器(评委)走 `EVAL_CONTAINER_PROXY` 代理,opencode 没设代理、直连 api.deepseek.com。
    12-02 上午 Mac 直连 DeepSeek 超时(代理正常),智能体会一直重试、不花钱也不出结果 —— 开跑前先在 Mac 上 `curl https://api.deepseek.com/` 看通不通。
17. **鲲鹏沙箱的后台同步用替身模拟(K04)**:评测容器里没有状态服务、root 同步进程、systemd 和 sudo。夹具里的 `start.sh`
    由 eval-init 放到后台,按 `docker/syncstatus.py` 的格式持续写 `/run/gsdb-status/kb-sync.json`(每 5 秒刷新,5 分钟不刷新
    sync-check 就会判「同步进程停了」);假 `sudo` 只认 `sudo -n /usr/local/sbin/gsdb-kb-admin <动作>`,转给 `fake_kb_admin.py`。
    产品的同步状态格式或运维程序的 JSON 改了,要跟着改替身,再用标准解自检。
18. **巡检智能体是按 harbor 0.27.0 的 `OpenCode.run` 写的**(`agents/inspect_opencode.py` 重写了 `run()`,只换执行命令,注册技能 /
    配置的两步与错误事件检查照抄):升级 Harbor 后先对照它的 `run()` 与 `_agent_env()`,有变化跟着改。
19. **巡检的 opencode run 会先于收尾与落盘退出**:run 在会话第一次空闲就退出,收尾那一轮靠 `inspect-run.sh` 的等收尾补进轨迹
    (`inspect-run.json` 的 `settle` 不是 done / error 时轨迹可能停在中间态,看 `inspect-run.log`);落盘守护进程在会话空闲 5 秒后
    落盘(另每 30 秒补账),等不到时看 `inspect-archiver.log`。等待时间别调得比题目时限还长。
20. **1.7.0 起 registry 下多了 `api/`(管控 API 登记)**:它不是 SQL 脚本定义,`script.load_script` 解析不了。评测侧遍历 registry
    取 SQL 脚本(如 `wl_import.py` 的只读标记)一律用产品的 `common.grmp.registry.sql_yaml_paths`,别再 `rglob("*.yaml")`。
    交付 DML 也分两份:`scripts.sql` 只有诊断脚本,管控 API 在 `scripts-api.sql`;回放 mock 的白名单两份都要导,
    只导前一份时平台侧全成「本环境未开通」(`bin/run.sh` 对巡检作业开跑前会查)。
21. **巡检题的标准解模式不是真实会话**(`lib/gsdb_inspect_oracle.py`):会话是合成的、opencode 接口是替身,插件的计时 / 拦截 /
    状态注释改正都不在;零反问的提问工具、report.md 与回答逐字相同两项判分标「标准解模式不判」(`○`)。自检全过只说明标准解
    和落盘、判分链路对得上,不代表真模型能零反问。落盘守护进程按文件加载(`/opt/agent/inspect_archiver.py`,`EVAL_INSPECT_ARCHIVER`
    可改),它的 `Archiver` / `settings_from` 或 `inspectlib.ocapi.Client` 的方法名变了要同步改替身 `OracleClient`;
    `bin/summarize.py` 不认标准解模式,别拿它汇总自检产物。
22. **发题命令的管道不能有后台进程握着**:智能体执行 `inspect-run.sh … 2>&1 </dev/null | tee opencode.txt`,docker exec 要等 tee
    收到 EOF 才返回。v1.7.0-rc2 真模型试跑两题都是脚本已跑完、exec 挂到 Harbor 超时(AgentTimeoutError):`start_bg` 原来写成
    `(cd … && setsid nohup cmd >> log 2>&1 < /dev/null &)`,后台跑的是整个「cd && cmd」列表,bash 为它分出的子 shell 留着原来的
    标准输出(这条管道)、一直等着 serve / 落盘守护进程。已改成重定向加在整个后台子 shell 上、子 shell 再 exec 成服务;opencode run
    的标准错误也单独进 `inspect-opencode-run.log`。单测 `test_pipe_closes_while_services_keep_running` 照 run_command 的写法跑一遍,
    服务常驻时管道必须马上关。以后在 inspect-run.sh 里加后台进程,同样整组重定向;排查时在容器里以 agent 身份看
    `/proc/*/fd` 里谁还指着那条 pipe(镜像里没有 ps,root 读不了 agent 进程的 fd)。
23. **报文要从标准输入交给 `opencode run`**:放在命令行参数里(不论带不带 `--`),opencode run 会把带空格的消息整个加上引号
    再发,会话里存成 JSON 字符串 `"{\"instance\": …}"` 而不是报文本身(rc3 实测,`'hello world'` 也存成 `"hello world"`)。
    插件把它当 INSPECT_TRIGGER_TEXT 注入,巡检编排按「纯文本触发」处理(告警、ref 全丢),落盘守护进程认不出报文对象,
    trigger.json 与发出的不同、ref 回填为空(rc3 INS-01 的 inspect_nas_report 就是这么挂的)。生产经过滤层的会话接口发消息,没有这个问题。
    inspect-run.sh 改成 `printf '%s' "$(cat 报文)" | opencode run …`;单测里的假 opencode 记下标准输入核对。
24. **run() 里读不到宿主机上的 agent 日志**:Harbor 要等 run() 返回、拷回日志目录后才生成轨迹;run() 里读宿主机那份
    inspect-trigger.json / opencode.txt 读不到(rc2、rc3 轨迹的用户一轮都还是带占位符的题面,事件流里的 error 也查不到)。
    `agents/inspect_opencode.py` 发题后再 exec 一次在容器里读回报文与 error 事件(readback_command / parse_readback),读不成才退回读宿主机。
