结论:从源码静态分析看,`app.run_job` 本身只做一件事——按入参 `p_job` 拼出要调用的过程名,再用动态 SQL(EXECUTE IMMEDIATE)执行它;当前缺少运行时入参采样与子过程计时,仅凭源码无法确定实际慢在哪一个被调用过程。

库里对应的候选子过程有三个:`job_daily_settle`、`job_merchant_stat`、`job_refund_check`。

请问:平时 `p_job` 都传哪些值?哪一个最慢?告诉我之后,我对被调用的那个过程再做一次存储过程调优。
