# 标准解:登录主库 → 先连续采样看走势(动态内存每 5 秒涨六七十 MB,一直在涨;约 T+1m30s 后哈希表停止增长,所以先采样)
# → 内存现场快照(实例总览 / 上下文 / 会话 / 算子:动态内存九成以上,HashBatchContext 一家独大,落到会话 140231864313600 的哈希连接)
# → 该会话此刻的运行态计划(哈希连接,关联条件只有收款账号;t_transfer 近 7 个分区建哈希表)
# → 体检(这条语句已执行二十多分钟;其余维度正常)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-memanalyze/scripts/memanalyze.py watch --session {session} --interval 5 --count 6
python3 /data/config/opencode/skills/gaussdb-memanalyze/scripts/memanalyze.py snapshot --session {session}
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --pid 140231864313600
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
