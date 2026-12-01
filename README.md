# gh_agent_k8s

把 opencode + GaussDB/openGauss DBA 技能集（最早来自 [gh_skill](https://github.com/sqlrush/gh_skill)）放进 Kubernetes：每个用户一个 Agent Pod，Pod 无状态，状态全部在 NAS 上；知识库导入与诊断运行分成两个镜像。

## 仓库分工（v1.4.7 起）

- **本仓库（测试仓库）**：唯一的代码来源，代码只在这里改。完整代码 + 行外自测用的模拟组件（模拟中间件 `agent/grmp_middleware/`、模拟 SSO、
  假 opencode、故障演练、测试与夹具），以及镜像构建、K8s 清单、发版台、验收题库（`acceptance/`）。
- **联合仓库 [gh_gs_k8s_agent](https://github.com/sqlrush/gh_gs_k8s_agent)（交付仓库）**：交付给行内的两个分支——`diag`（诊断技能包）与
  `kbimport`（知识库导入技能包），只有 `common/`、`skills/`、`AGENTS.md`、SQL 白名单（诊断包）与自动生成的补充说明。
  由 `delivery/transform.py` 从本仓库的发布标签生成，不手工改（见 `delivery/README.md`）。
- **gh_skill（单机版）**：停在 `skills-v12.25`，不再同步；`agent/UPSTREAM` 保留历次同步记录。

## 设计

[docs/specs/2026-09-15-k8s-containerization-design.md](docs/specs/2026-09-15-k8s-containerization-design.md)

要点：

| 项 | 决定 |
|---|---|
| 状态 | 全部在 NAS（RWX PVC），Pod 用 `subPath` 只挂自己那一层 |
| SQLite | 在 runtime Pod 内运行，`opencode.db` 直接位于 NAS 挂载路径；NFSv4.1 + `local_lock=all` + 单 Pod 独占 + 优雅停机 + 启动自检 + 退出备份 |
| 镜像 | `gaussdb-agent-runtime`（诊断 skill + 知识库查询）、`gaussdb-agent-kb-import`（知识库导入）、`gaussdb-agent-frontend`（deepseek-harness 前端改造，无状态） |
| 接入 | 后端 Pod 内只跑 `opencode serve`；Web 走 frontend；CLI 用 `opencode attach`；frontend 在后端镜像完成后做 |
| 网关 | 平台按工号建 Pod、回收 Pod；本仓库提供 Pod 模板与环境变量契约 |

## 组件

| 组件 | 数量 | 状态 | 谁做 |
|---|---|---|---|
| 接入网关 Pod | 1 个 Deployment，2 副本 | 无状态 | 平台（或本仓库出 `gaussdb-agent-gateway`） |
| frontend Pod | 1 个 Deployment | 无状态 | 本仓库，第二版 |
| runtime Pod | 每人 1 个 | 无状态，数据在 NAS `users/<工号>/` | 本仓库出镜像，网关创建 |
| kb-import Pod | 1 个，管理员共用 | 无状态，数据在 NAS `kb/`（知识库索引 `kb/index/store.sqlite` 由它写，runtime 只读） | 本仓库出镜像 |
| NAS | 1 个 RWX PVC | 唯一的状态所在 | 平台提供 |

用户的历史会话不需要「还原」：新 Pod 挂上 `users/<工号>/`，opencode 打开里面的 `opencode.db`，历史自动出现。

## 目录（规划）

```
agent/       技能代码(common/ skills/ scripts/ tools/ tests/ …),在本仓库开发(最早来自 gh_skill,UPSTREAM 记录历次同步)
docker/      Dockerfile(base → runtime / kb-import)、entrypoint.sh、podctl.py(+tests)、opencode.jsonc.tmpl
k8s/         base/(命名空间、NAS PVC、ConfigMap、角色表、NetworkPolicy) templates/(按工号渲染的 runtime / kb-import) local/(Mac 专用覆盖)
scripts/     vendor-from-gh-skill.sh、build-images.sh、smoke-image.sh(+tcp-forward.py)、k8s/provision.py(网关建 Pod 的参考实现)、k8s/verify-cluster.sh
docs/        交付文档(见下) + 内部件:specs/ 设计、plans/ 计划、security/ 扫描报告、env-contract.md 环境契约
gateway/     接入网关(认工号、按工号建/收容器、反向代理),第四个镜像
delivery/    转化脚本:发布标签 → 联合仓库的交付分支(diag 诊断技能包、kbimport 知识库导入技能包)
acceptance/  验收题库:跑题、评分、出报告
```

## 交付文档

`docs/` 下这几份会随交付包发出去（`specs/`、`plans/`、`security/` 不发）：

| 文档 | 给谁 | 内容 |
|---|---|---|
| `快速搭建-K8s.md` | 实施 | 最简路径，每条命令带预期输出 |
| `快速搭建-Fuyao沙箱.md` | 实施 | 鲲鹏 + openFuyao 沙箱的简易安装（测试环境），含各项资料找谁要、怎么拿 |
| `从源码构建到K8s运行-完整手册.md` | 实施 / 开发 | 从 GitHub 拉代码、自己构建四个应用镜像（标准知识库镜像从镜像仓 / 离线包取）、推仓库、部署到浏览器里用起来，图文、每步带实测输出 |
| `单机演示-不用K8s.md` | 售前 / 试用 | 一台 Docker 机器跑起来，含状态持久化与异常终止的演示脚本 |
| `命令卡-测试环境搭建.md` | 实施 | 逐条操作 + 排查，不要求懂 K8s |
| `部署手册-从零到上线.md` | 实施 / 运维 | 十个阶段，从拉镜像到上线检查表 |
| `接入手册-SSO与K8s.md` | 架构 / 安全 | 架构、隔离三层、生命周期、待确认事项 |
| `对接清单-各方要做什么.md` | 各团队 | 按团队分节的接口契约与验收，可单独转发 |
| `参数手册.md` | 运维 | 全部参数、默认值、下限、配错的后果 |
| `功能清单-容器版.md` | 决策 | 相对非容器版新增的能力，与三条如实说明 |
| `仓库结构说明.md` | 开发 / 接手 | 每个目录与重点文件的作用，附「我要改的东西在哪」对照表 |

## 构建与冒烟（Mac + OrbStack）

```bash
scripts/build-images.sh dev                       # 本机架构;--platform linux/amd64,linux/arm64 交叉
PATH=$HOME/p2venv/bin:$PATH python3 -m pytest docker/tests -q   # podctl 单测
bash scripts/smoke-image.sh dev                   # 12 项冒烟,需要 ~/kf-verify 的 8779 mock 与 ~/.gdaa/grmp.env
```

## 状态

- 2026-09-17 阶段 1 完成（`agent-v0.1`）：技能侧 Pod 适配，gh_skill 同步发布 `skills-v12.10`。
- 2026-09-17 阶段 2 完成（`agent-v0.2`）：`gaussdb-agent-runtime` / `gaussdb-agent-kb-import` 两个镜像（x86_64 + aarch64）可构建，13 项冒烟通过。
- 2026-09-17 阶段 3 完成（`agent-v0.3`）：k8s 清单、`provision.py`、OrbStack 集群 13 项验证通过（含 NetworkPolicy 生效）。
- 2026-09-17 Web 路径端到端通过（`agent-v0.3.1`）：`opencode serve` 自带的 Web 界面经基本认证可用，API 建会话 → 模型经中间件诊断 → 导入引导 → 会话落 NAS；顺带修了只读根文件系统下配置加载失败的问题。
- 2026-09-17 `agent-v0.3.2`：工作目录首次启动 git 初始化，Web 界面按项目路由落地（无头浏览器截图验证）。
- 2026-09-17 阶段 4 完成（`agent-v0.4`）：`scripts/package-images.sh` 出离线交付包（两架构镜像 tar.gz + sha256 + k8s 清单与文档），从包里装回镜像再跑冒烟 14/14；`docs/delivery-容器化交付手册.md`（交付物、平台必做、SQLite/NAS 客户确认表、压测方案、冒烟、回滚）。
- 2026-09-18 `agent-v0.3.3`：CLI `opencode attach` 与管理员经模型导入两条路径端到端验证；`agent-v0.4.1`：知识库文件模式检索缺口修复（纯中文现象提问命中案例；gh_skill 同步 `skills-v12.11`）、网关文件上传契约定稿、镜像 trivy 扫描与加固（`docs/security/trivy-scan.md`）。
- 2026-09-18 `agent-v0.5`：客户中间件加固——GRMP 请求头带 Appkey / Timestamp / Signature（纯 Python SM2/SM3，旋钮全可配，gh_skill 同步 `skills-v12.12`）；私钥走共享 Secret `grmp-sm2`；`k8s/overlays/{test,prod}` 样例（同一镜像只换 ConfigMap）；签名 e2e 10/10 含场景矩阵 60/60。
- 2026-09-18 `agent-v0.6`：新 skill `gaussdb-kb-init`（入库前标准化：word / pdf / txt / 照片 / 表格 → 六要素统一 md，再交 kb-import 入库；照片由模型看图，不做 OCR），**只在 kb-import 镜像里**；抽文本逻辑搬到 `common/kb/extract.py` 共用；gh_skill 同步 `skills-v12.13`。
- 2026-09-18 `agent-v0.6.1`：标准化→导入的交接（案例出处指回客户原件、已定字段核对）。
- 2026-09-19 `agent-v0.7`：SM2 签名换雅可比坐标 + 固定基点预计算 + 缓存公钥/ZA，单次 10.3 ms → 0.72 ms（**14x**，纯 Python 零依赖）；gh_skill 同步 `skills-v12.15`。
- 2026-09-23 `agent-v1.1.0`–`v1.1.5`：大盘前端（第四个镜像 `gaussdb-agent-frontend`）与真数据全面测试的修复。
- 2026-10-16 `agent-v1.2.0`：大盘两种风格与直达链接、按时间段筛选；网关起不来时说清原因、知识库管理员入口、读 `agent-roles`；新工号首次登录不再因目录属主崩溃；api 模式库名核对与实例别名；WDR 按时间段定窗口；一键诊断 `runtime-doctor.sh`；池化沙箱；第 5 个镜像（向量库）。逐条见 `docs/版本说明.md`。
- 2026-10-19 `agent-v1.3.0`：**时间段**——「最近 N 分钟 / 某个时间段」的 Top SQL 与时段体检（说明实际评估的是哪一段、为什么）；**死锁日志解析**（用户贴日志段，解析出环、语句、牺牲者与改法）；新 skill `gaussdb-config`（参数体检）；健康检查补冻结水位、占用量、同步提交、WAL 槽、线程池、分区数；膨胀估算；WDR 修正 DB time 少报与内连接漏行、各维度元凶从宽集里找、溢出归到语句；空闲窗口与自相矛盾的比例不再判告警；大盘显示时段报告。白名单新增 13 条、更新 9 条。逐条见 `docs/版本说明.md`。
- 2026-10-26 `agent-v1.4.0`：**固定池化**（部署时固定 N 个 Pod × K 个槽位，粘性保留，回来 0–1 秒恢复，满员排队与提前转保留）；**凭据代理**（中间件令牌、SM2 私钥、模型 Key 不进模型所在的容器）；opencode 工具权限写进配置真正执行；**回答模板化**（各类回答固定版式、两种读者、知识引用上色并注明出处）；**知识库八类类型与 L0–L3 渐进式披露、官方文档集**；故障注入验证后的取数修正。白名单增量 12 更新 + 3 新增（共 126 条）。gh_skill 同步 `skills-v12.19`。
- 2026-10-27 `agent-v1.4.1`：**内网网页导入知识库（网页剪藏）**——需要登录的 Wiki / Confluence / 门户页面，知识库管理员在已登录的浏览器里点书签「导入知识库」，剪藏页交给本人导入容器，模型按现有流程整理（工单六要素、规范条款化、八类模板），原网页挂成 L3 证据；第一次由模型一步一步带着装书签，书签用不了时另存 .mhtml 拖进剪藏页；**扫描件 PDF 看图转录**；**PPT（.pptx）导入**。白名单不变。gh_skill 同步 `skills-v12.20`。
- 2026-10-27 `agent-v1.4.2`：**GaussDB 官方文档集随部署自动装上**——作为标准知识库发布在第五个镜像 `gaussdb-agent-kbstd` 里，`kubectl apply` 后一次性 Job 装进知识库（逐文件核对、同版本跳过、不碰客户知识、不要网络）；离线包变为五个镜像。白名单不变。gh_skill 同步 `skills-v12.21`。
- 2026-11-03 `agent-v1.4.4`：**发版台**（跳板机上一条命令起：资源扫描、变更预览确认、池子按槽位在线替换、冒烟真实对话，首次部署 / 升级 / 回滚同一套流程）；**知识库处置的「取代」**（策略变了由模型判断、管理员确认，旧做法标失效保留历史）；修复：管理员在导入环境查的知识库状态大盘看不到、非 gaussdb-agent 命名空间建不起用户容器、空闲槽位重启后下一个人一直「准备环境」。白名单不变（128 条）。gh_skill 同步 `skills-v12.23`。
- 2026-10-30 `agent-v1.4.3`：**存储过程源码的 ADM_SOURCE 兜底**——开了对象隔离的库，存储过程诊断与调优在 pg_proc 取不到源码时改查 ADM_SOURCE（包内过程从包体里切出，报告标出出处与包体行号）；取不到时报告写明原因，没有读权限给出授权语句（由客户 DBA 决定）。白名单新增 2 条，共 128 条。
- 2026-11-04 `agent-v1.4.5`：**两份根提示词**（诊断环境、知识库导入环境各一份，问到对方的功能时说明本环境不含）；**根规范随镜像发布**（检索顺序 本行知识库 → 根规范 → 模型自带知识，NAS 挂不上时照样按原路径检索；镜像预留三份模板，行内部署时用离线包里的 `rootspec-overlay.sh` 换成正式规范）；提示词与脚本输出不再用「客户」指代行方，根提示词不带版本标记。白名单不变。gh_skill 同步 `skills-v12.24`。
- 2026-11-04 `agent-v1.4.6`：**Top SQL 只列业务 SQL**（内核与数据字典、会话设置与事务控制、运维管理、中间件自身的语句一律排除，慢 SQL / 健康检查 / WDR 同一口径）；**回答里不出现系统 SQL**（锁等待恢复、存储过程核对写要做的事）；提示词「贵行」改「本行」、安全红线并入禁止行为、路径写环境变量、报告交给行方前端。白名单不变。gh_skill 同步 `skills-v12.25`。
- 2026-11-05 `agent-v1.4.7`：**诊断站在应用 DBA / 运维 DBA 的角度**（行方要求：指标异常追到引起它的 SQL、会话、应用、表；处置先应用再运维，参数只在典型场景、只限允许清单；不讲内核实现）；补上三个场景——大字段写入致 xlog 膨胀（健康检查 WAL 维度、WDR 写入来源、Top SQL 按写入排）、DDL 锁表（锁队列补回被堵的业务会话）、子事务卡 xmin（指出持有最老 xmin 的会话）；**测试仓库与交付分支**（`delivery/transform.py` 生成联合仓库的 `diag` / `kbimport`）。白名单新增 9、更新 2（共 137 条）。gh_skill 停在 `skills-v12.25`，不再同步。
- 2026-11-06 `agent-v1.4.8`：**api 模式登录时库名在实例上存在就放行**（中间件按实例 IP 固定连 postgres，用户填业务库名原来一律登录不了）；会话另记取数库；对其他库的 SQL 现取计划找不到对象时说清原因，explain 按 id 改给历史里的真实执行计划
- 2026-11-06 `agent-v1.4.9`：**库名与 schema 的限制全部放开**（库名核对不再拦登录；同名表跨 schema 取一个照常跑；历史里的默认搜索路径不再整串拒掉）；**业务库的 SQL 按执行历史调优**（中间件固定连 postgres 时）；技能包补充说明写明升级时保留 `common/config.yaml`
- 2026-11-08 `agent-v1.4.10`：**修复行方技能质量测试报告的问题**（补全表名误伤函数里的 FROM、SQL 审查分句与注释、慢 SQL 被截成 5 条、CREATE INDEX 解析等）；受限账号下 Storage 只量有权限的；平台运维账号的 SQL 不进业务榜单；慢 SQL 脚本失败时改走 Top SQL；**部署自检**
- 2026-11-11 `agent-v1.4.11`：**按行方方案切到业务库执行（dbName）**——登录给了业务库，执行计划、表结构、索引、统计信息、存储过程在该库上取，SQL 历史与 WDR 快照仍在 postgres；白名单按读取对象重划执行库（46 条业务库，原 appbusiness 里读历史 / 快照的改回 postgres），登录用探针核实「已直连」，部署自检新增两项；登录从 3 轮合成 1 轮。白名单增量 `scripts-delta-20261111.sql`（新增 1、更新 71，共 138 条）。
- 2026-11-11 `agent-v1.4.12`：**行方白名单没导入 20261111 增量时也不报错**——声明了 dbName 的脚本不再传空（不切库就明确传 postgres，报「数据库[]不存在」时按 postgres 重试一次），按 sql_id 取执行计划恢复；查慢存储过程为空时分清是没切到业务库、参数关着还是还没有调用记录；白名单不变（138 条）。
- 2026-11-12 `agent-v1.4.13`：**行方上生产前的稳定版**——界面上不再出现报错原文（不带中间件地址与接口路径，原文进本机日志按编号查）；不再发两段 SQL（取计划一律补全表名单条执行，8 条两段 SQL 的脚本不再交付）；视图没数据时换 SQL 取（SQL 级内存改从执行历史取、WDR 写入来源改读实时累计），换不了的写「这一部分无法查询」、其余照常；新增白名单核对小工具。白名单增量 `scripts-delta-20261112.sql`（新增 2，共 132 条）。
- 2026-11-16 `agent-v1.4.14`：**交互耗时分析 + 死元组 SQL 修复**——新增报告脚本 `common/timing/cli.py`（纯脚本统计，不调模型），按提问 → 每轮模型调用 → 等首字 / 思考与输出 / 工具（其中 GRMP 与数据库）/ 空档 统计用时并写出慢在哪，技能每次调 GRMP 自动记录用时；死元组清单与锁堵塞成对明细的时间差改用 date_part + clock_timestamp，修 M 兼容业务库上报 un support type。提示词未改。白名单增量 `scripts-delta-20261116.sql`（更新 2，共 132 条）。
- 2026-11-19 `agent-v1.5.0`：**新增 Fuyao 沙箱运行模式（预览）+ 诊断技能修复**——网关可在 openFuyao 沙箱平台上为每人起一台微型虚拟机（`RUNTIME_MODE=fuyao`，诊断、导入各一台；集群里新增状态服务与凭据代理服务；运维管理员可看资源大盘；平台三项安全前提落实前只用于测试环境，见《Fuyao沙箱部署手册》）；按需、固定池化行为不变。诊断技能：部署自检读不到本地脚本定义时不再中途退出；4 条业务库脚本的拼接改用 concat（M 兼容模式下 `||` 是逻辑或），白名单增量 `scripts-delta-20261119.sql`，导完仍是 132 条；64K 页内核下前端与标准知识库安装不再被 OOM 杀
- 2026-11-23 `agent-v1.5.1`：**业务库 M 兼容**——现场在 M 兼容业务库上报错的诊断脚本改成 A / M 两种兼容模式都能执行的写法（分区体检、表写入计数、统计信息过期、SQL 审查的表 / 索引清单、过程模糊查找等）；登录识别业务库兼容模式并写进登录输出，M 库上存储过程源码不走 ADM_SOURCE、语句检查与取表名按 MySQL 词法；模型按兼容模式写改写语句（根提示词加 3 行，新增 M 兼容写法参考）；部署自检加 `--m-trial`。白名单增量 `scripts-delta-20261123.sql`（更新 13，仍 132 条）
- 2026-11-25 `agent-v1.5.2`：**业务库 M 兼容第二轮：取回来的值**——M 兼容业务库上中间件把布尔列取成 `[B@…`（原值丢失），健康检查报「无法识别的布尔取值」、SQL 调优与 vacuum 报错、SQL 审查把每张表判成没有主键；业务库脚本的输出列全部改成 M 兼容库能原样取回的类型（布尔 → 1/0、名字类 → 文字），新增 YAML 格式执行计划供 M 库上的代价推演用，布尔解析认不出就报错，部署自检 `--m-trial` 检查取回来的值，模拟中间件加 `--m-jdbc`。提示词未改。白名单增量 `scripts-delta-20261125.sql`（新增 1、更新 21，共 133 条）
- 2026-11-26 `agent-v1.5.3`：**老浏览器上的对话页、三条报错提示**——Windows 7 上的 Edge 109、360 企业安全浏览器（Chromium 108）打开对话页，行内代码显示成黑块（`color-mix()` 要 111+）；网关给对话页加老浏览器兼容补丁（新浏览器上不起作用，`LEGACY_COMPAT` 可关）。「调用方不存在」提示核对 `GRMP_APPKEY`，内存分析 WLM 层只回「执行失败」时先说权限并给验证 SQL，部署自检 `--m-trial` 标出不交付的脚本；《快速搭建-Fuyao沙箱》的 `GRMP_APPKEY` 改成要填。提示词未改，白名单不变（133 条）
- 2026-11-30 `agent-v1.5.4`：**做不到的讲清原因、能自己解决的自己解决；Fuyao 在内网与做源地址转换的集群上可用**——结论分三类（建议改 / 不需要改 / 需要用户补充信息），不再写「未找到已验证方案」，做不到的统一出「限制说明」（真实原因、要开放什么、开放后能做到什么）；SQL 调优经中间件也比较改写的估算代价、表函数调用改道存储过程调优、统计陈旧先请 ANALYZE；存储过程动态调用反问用户、取不到源码讲清原因；白名单对齐 SQL（`scripts-align.sql`）代替按顺序导增量；Fuyao 模板预装系统包、网关找沙箱先核实身份并用沙箱自报的地址。白名单不变（133 条）。
- 2026-12-01 `agent-v1.5.5`：**回答降噪；生产禁查的 ASP 内存视图不再查询；内存冲高时定位到会话、SQL 与算子**——同因的「无法查询」只说一次、一维出错只这一维不可用、排除口径挪到末尾、环境事实不当发现；审计日志查询与 COPY 不进业务榜单；复制槽保留位置无效的不判风险；时段锁回看改读落表的 gs_asp（最近还没落表的那段写明看不到）；内存分析在 `resource_track_level = query` 下按会话拆内存上下文定位算子、事后按 SQL 的排序 / 哈希统计与执行计划推断；模型配上下文上限、超长报错改写后自动压缩。白名单增量 `scripts-delta-20261201.sql`（新增 5、更新 2，共 135 条）。提示词与工具的逐条修改见交付目录《v1.5.5 提示词与工具修改说明》。
- 2026-10-23 `agent-v1.3.2`：**慢 SQL / Top SQL 排除 GaussDB 自己的系统 SQL**（慢 SQL、Top SQL、健康检查、WDR 都写明排除了几条，`--include-system` 可看全）；**知识库向量库改为 sqlite-vec**（NAS 上一个索引文件，vectordb 组件下线，离线包变为四个镜像）；**知识库导入能看照片**（`MODEL_INPUT_MODALITIES` 声明图片输入，HEIC / TIFF 自动转 jpg）。白名单不变。gh_skill 同步 `skills-v12.18`。逐条见 `docs/版本说明.md`。
- 2026-10-22 `agent-v1.3.1`：**时段锁回溯**（从活跃会话采样事后还原某段时间谁挡了谁、阻塞链的根）；**历史真实执行计划**（文本带占位符时给当时真实执行的计划，WDR 附录直接附上）；sqltune 支持搜索路径串；大盘深挖首句窗口带秒；部署手册写明事后分析依赖的保留期参数。白名单新增 5 条。gh_skill 同步 `skills-v12.17`。逐条见 `docs/版本说明.md`。
- 剩下的在客户侧：NFS 压测 5 天、客户确认、网关（阶段 5）、**签名口径逐项确认**（交付手册 §7）；frontend 改造看客户要求。路线图见 `docs/plans/2026-09-17-roadmap.md`。

## 安全

本仓库公开。不放客户名称、地址、令牌、凭据；Secret 与 ConfigMap 只有样例。
