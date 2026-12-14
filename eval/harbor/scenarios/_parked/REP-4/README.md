# REP-4 留档(本轮不做)

剧本:`harbor/2026-12-07-harbor剧本/07-REP-复制.md` § REP-4(夜里同步备落盘变慢 → 主库提交排队 → 计息变慢,锁等待超时只是下游)。

本轮题目收成 10 道、时间线都比较简单,REP-4 需要改回放引擎核心(按天的补丁段、夜里停跑、批量循环会话),
所以先挪到这里。以 `_` 开头的目录 `scene_task.py` 会跳过,这里的东西不进评测、不进题库。

**`core.patch` 里的核心改动没有进仓库**,仓库里的 `model/load.py`、`model/history.py`、`state.py`、`README.md`
都是原样,也没有 `model/loops.py` 和对应测试。

## 目录内容

| 文件 | 说明 |
|---|---|
| `world.yaml` | 场景世界(由 `tools/gen_world.py` 生成,开头注释写了校准口径和取舍) |
| `instruction.md` / `reference.md` / `gates.yaml` / `oracle/` | 题面、参考答案、门槛、标准解 |
| `core.patch` | 引擎核心改动(7 个文件,`patch -p1`,以 `gh_agent_k8s-161` 仓库根为基准) |
| `tools/gen_world.py` | 重新生成 `world.yaml`(输出与现有文件一致) |
| `tools/calib.py` / `tools/calib_state.py` | 在 T+10s 跑白名单脚本 / 直接读 State,汇总两晚 WDR 窗口的数字 |

## 恢复方法

```bash
cd gh_agent_k8s-161                          # 仓库根
patch -p1 --dry-run < eval/harbor/scenarios/_parked/REP-4/core.patch && \
patch -p1 < eval/harbor/scenarios/_parked/REP-4/core.patch
mv eval/harbor/scenarios/_parked/REP-4 eval/harbor/scenarios/REP-4   # tools/ 里的 BASE 路径要改回 parents[2]
cd agent && python -m pytest -q -p no:cacheprovider tests/test_grmp_replay_*units.py
python -m grmp_middleware.grmp_mock.replay.check --world ../eval/harbor/scenarios/REP-4 \
    --world ../eval/harbor/scenarios/LCK-3 --world ../eval/harbor/scenarios/SQL-3   # 每个都要 0 条
```

2026-12-08 在 Mac 上验证过:当时的仓库干净复制一份,打补丁没有冲突,全量单测 665 passed(含补丁带的两组测试)。
仓库以后再改 `load.py` 的话,补丁可能要手工合。

## core.patch 的改动范围

| 文件 | 增 / 删 | 内容 |
|---|---|---|
| `model/load.py` | +214 / −46 | 补丁段:`daily: [起, 止]` 每天按剧本钟点套用、速率写绝对值(不乘昼夜系数);`{from, until}` 只套一段;段里可写 `waits: {lock_ms: 次数}`、`named: 0~1`(这部分执行由点名会话代表)、`stall: 1`(段里开始的执行到段末才返回)。停跑(quiesce)支持选择器 `{all, daily, except_sqls, except_apps, apps, sqls}`。执行历史 `slow` 可写 `skew`。 |
| `model/history.py` | +1 / −1 | 慢执行时长的噪声键带上 `sql.id`(不同 SQL 不再拿到同一串时长) |
| `state.py` | +5 / −0 | 文件末尾 import `model/loops.py` 登记会话来源(放末尾是为了避免循环 import,有注释) |
| `model/loops.py` | 新增 301 行 | 批量循环会话:N 个固定连接每天定点开跑,从同一队列领块(执行 → 提交),按 SQL 与提交此刻的单次耗时推出每块起止,会话、块内的事务号锁与表锁都从这条时间线来;`loops.blocks_at` 查块号 |
| `replay/README.md` | +15 / −2 | 上面这些写法的说明 |
| `tests/test_grmp_replay_loadpatch_units.py` | 新增 175 行 | 补丁段、按天停跑、named / waits / stall / skew |
| `tests/test_grmp_replay_loops_units.py` | 新增 146 行 | 循环时间线、会话、锁 |

### 批准时提的 6 条修改要求(都还没做,恢复时要先做完)

1. 补丁段 / 停跑的代码拆到 `model/load_patch.py`,`load.py` 不超过 800 行。
2. `named` 既能写数字,也能按分量写映射(如 `{lock_ms: 1}`)。
3. 循环的性能:按天预先算好时间线,查询用 bisect(O(log n)),不要每次从头推。
4. 单测:循环推出的块数与 SQL 负载里积分出的 UPDATE / COMMIT 次数相差不超过 0.5%;计息平时约 01:26 跑完,出事那晚约 01:37。
5. 块的事务号在块开始时从 `st.im.xid.value(t)` 取。
6. 全量单测全绿,`check.py` 跑 REP-4 / LCK-3 / SQL-3 都是 0 条。

## 校准结果(快照 9096→9097 前一晚 / 9120→9121 当晚,01:00:02–02:00:02)

| 项 | 前一晚 | 当晚 |
|---|---:|---:|
| DB_TIME(秒) | 22,818.6 | 153,032.4 |
| DB CPU(秒) | 12,448.8 | 12,391.0 |
| 数据文件读(秒) | 1,450.0 | 1,463.0 |
| WALWrite(秒) | 1,028.0 | 1,019.3 |
| BufferContentLock(秒) | 1,424.0 | 1,436.0 |
| transactionid(次 / 秒) | 257 / 39.8 | 331 / 141.6 |
| 等同步备落盘(秒) | 1,675.9 | 131,879.1 |
| COMMIT 次数 | 1,523,140 | 1,492,260 |
| COMMIT 耗时 / CPU(秒) | 2,133.9 / 31.0 | 132,327.8 / 30.4 |
| redo 写次数 | 240,920 | 240,937 |
| PLAN_TIME(秒,时间模型通用修正之后) | 460.0 | 460.9 |

- 日终计息:40,050 块、12,411 秒、CPU 8,010 秒;当晚 01:37:13.6 跑完。
- ASP:188 个样本,平均活跃 78.2,其中等提交同步 70.4;锁样本 14 个(9 个 COMMIT 的 `wait wal sync` + 5 个 UPDATE),没有多余的。
- 语句历史 16,601 条(COMMIT 16,558;UPDATE 42,其中 7 条是 5 秒超时)。
- 冒烟:标准解 9 条命令全过,`check.py` REP-4 0 条。

## 取舍(详见 `world.yaml` 开头注释)

- 慢时段转账 395.45 笔/秒(按 WDR 提交次数反推),不用剧本的 397。
- 夜里转账 412 笔/秒,比统一环境白天的 295 还多;只改夜里,白天不动。
- 快照取整点 +2 秒;ASP 秒位取 1,两处都对得上 188 个样本。
- 停顿期间的低提交率和停完补上只写在 COMMIT 上,转账语句按慢时段平均速率写。
- 计息由循环推出 01:37:13.6 跑完(剧本 01:37:00,差十几秒)。
- 备机落盘延迟带抖动;trade-svc 连接池 160(统一环境是 300)。
- 夜里统一环境的其余 SQL 全部停跑;COMMIT 次数因噪声 warp 与目标差 ±60–70 次。

## 可见性注意

- `wait wal sync` 属于 STATUS 类等待,等待事件和 WDR 脚本按惯例不计入,要看 ASP / 语句历史里的等待。
- COMMIT 不进业务 Top SQL,要 `topsql --include-system` 才能看到。
- 库里没有任何备机备份的痕迹(备机为什么慢在库外)。

## 与仓库的关系

时间模型的通用修正(`model/aggregates.py`:PARSE / PLAN 等按比例拆的底数扣掉等同步备、等锁的排队时间,
扣掉的部分全算进 EXECUTION_TIME)已经单独进了仓库,不在 `core.patch` 里;上表 PLAN_TIME 是修正后的数。
`reference.md` 里原先「PLAN 跟着 DB_TIME 按固定比例涨」的说明已删掉。
