主库 db-primary(coredb 库)上的持仓同步过程 trade.p_sync_position 今天特别慢:平时半个小时左右就跑完,今天到现在还没跑完。看语句统计,里面那条写日志表 log.t_pos_sync_log 的 INSERT 耗时最高,是日志表有问题吗?要怎么处理?

用中文回答。
