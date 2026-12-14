# 标准解(巡检,标准解模式由 oracle_run.py --inspect / replay_smoke 合成会话并注入 INSPECT_* 环境;start 以注入的报文为准,
# 下面 heredoc 照抄 trigger.json,{session} 取回执里的 --session)。
# → start → 体检:总览(命中率、连接、最老事务)、事务 / 连接 / 复制
# → render:巡检无待处理异常(healthy),命中率作一条观察项;第一次返回复核清单(退出码 3),加 --peer-reviewed 重交,通过后自动定级。
# 早先首诊把 trade-svc 一百多个空闲连接误列成候选「连接数逼近上限」,证据门因此不收 healthy;triage-fixes 修掉误报后按 healthy 收口。
# 没给库名按 postgres 登录:gaussdb-vacuum 看不到业务库 coredb 的表(配置表死元组这项 L0 下看不到)。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "source": "调度平台", "ref": "DAILY-$(date -d 'now' '+%Y%m%d')"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "日检:总览(命中率、连接、最老事务)" -- gaussdb-health --include overview
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "日检:事务、连接、复制" -- gaussdb-health --include xact,conn,repl
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"healthy","observations":[{"metric":"缓存命中率","value":"96.83%","note":"低于 99% 经验线，但近 7 天同期都是这个水平，物理读大多落在操作系统缓存上，暂不处理"}]}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"healthy","observations":[{"metric":"缓存命中率","value":"96.83%","note":"低于 99% 经验线，但近 7 天同期都是这个水平，物理读大多落在操作系统缓存上，暂不处理"}]}
JSON
