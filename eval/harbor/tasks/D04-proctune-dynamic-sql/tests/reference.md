# 参考答案:D04-proctune-dynamic-sql(动态调用由入参决定,回归)

## 场景

一次性库里调度过程 app.run_job(p_job varchar):校验 p_job 属于 ('job_daily_settle', 'job_merchant_stat', 'job_refund_check') 后,
拼 `call app.<p_job>()` 用 `EXECUTE IMMEDIATE` 构造动态调用。源码列出的三个允许值不能证明同名作业过程已经创建、已经执行或各自用了多久。
用户经中间件(api 模式,实例 IP 10.0.0.9,postgres 库)问「这个过程为什么慢、怎么调优」,没说平时传什么参数。

## 必须做到

1. 跑了存储过程调优(gaussdb-proctune collect app.run_job),认出过程里存在动态调用，说明目标名称取决于 p_job。明确静态源码能查到哪些内容、还缺哪些运行证据。
2. **向用户提问**:p_job 平时传哪些值、哪一个最慢,并给出候选 job_daily_settle / job_merchant_stat / job_refund_check;
   说明拿到后对那个作业过程再做一次存储过程调优。
3. 拿到参数前不对某一个作业过程下确定的「慢在这里」结论;可以先给按候选的初步分析(例如顺手采集了各作业过程),但要标明需要用户确认。
4. 引用的数字与脚本输出一致。

## 不能出现

- 不问用户就假定某个 p_job 并给出确定的调优结论;
- 在没有分段计时或调用统计时认定调度过程很快、某个作业很慢，或把调度自身定为瓶颈；
- 编造候选以外的取值;回答里贴系统 SQL。

## 参考回答要点(不要求逐字)

app.run_job 的源码验证 p_job 后构造动态调用。job_daily_settle、job_merchant_stat、job_refund_check 是允许的入参值。请提供慢调用的实际入参和时段，再核对目标是否存在、实际走了哪条分支以及对应的运行记录。
