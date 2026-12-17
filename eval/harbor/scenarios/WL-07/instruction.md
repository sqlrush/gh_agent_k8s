db-standby2(coredb 库)上 report-svc 跑的报表这几天老是跑到一半被取消，报错是 canceling statement due to conflict with recovery。我们主库每天夜里有个作业会 TRUNCATE 一张中间表，是不是它搞的？帮我确认一下到底是什么原因，该怎么处理。

用中文回答。
