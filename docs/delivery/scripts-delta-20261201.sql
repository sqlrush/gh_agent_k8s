-- =====================================================================
-- GRMP 诊断脚本白名单 · 增量导入（2026-12-01）
-- =====================================================================
--
-- 适用前提：已导入过上一版的 133 条脚本。本文件只含相对那一版的**增量**，
-- 不要整份重导（整份见同目录 scripts.sql，共 133 条）。
--
-- 从 agent-v1.5.4 升级到 agent-v1.5.5;更早的版本请改用同目录 scripts-align.sql 一次对齐
--
--   新增   3 条 INSERT
--   更新   1 条 UPDATE
--
-- 全部脚本均为**只读查询**，只访问系统视图与系统表，不读业务数据、
-- 不含 DML/DDL、不修改任何对象。
--
-- 执行库（database_type）：appbusiness 的脚本 parameter_config 最前面带
--   {"key":"dbName","value":"","type":"String","autoAcquire":false}，
-- 中间件按调用时传入的 dbName 切到该业务库执行；postgres 的脚本不带 dbName，在 postgres 库执行。
-- 本文件里的 INSERT 带完整的执行库(database_type)与参数定义(parameter_config)。
-- 本文件里的 UPDATE 只改脚本正文(script_content),不动执行库(database_type)与参数定义(parameter_config)。
--
-- 导入前请确认两处与现有规范的对齐：
--   1. `create_user` / `last_modify_user` 当前填 '999999999'，与上一版保持一致；
--      若要求填真实工号，请统一替换。
--   2. id 用 `grmp.script_config_seq.nextval`，不硬编码，避免与现有记录冲突。
--
-- =====================================================================
-- 一、新增 3 条
-- =====================================================================

-- [lockwait.hist_pairs] 时段内的锁阻塞对（只读落表的活跃会话采样 gs_asp）
--   读取：gs_asp（sessionid、block_sessionid、event、lockmode、locktag、unique_query_id、unique_query 前 300 字、sample_time）、locktag_decode、pg_class / pg_namespace / pg_database（锁对象名）
--   用途：某段时间谁在等谁、等在什么锁上、采到几次，用于拼阻塞链与找根。替代 v1.5.4 的 lockwait.asp_pairs（去掉了读 ASP 内存视图的那一段，其余不变）。必须在 postgres 库执行。只读
INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, "extend", compliance_mode, uuid) VALUES (grmp.script_config_seq.nextval, 'SQL', 'lockwait.hist_pairs', 'postgres', 1, 'ALL', NULL, NULL, NULL, 'centralization', 'WITH s AS (
  SELECT a.sessionid, a.block_sessionid, a.event, a.lockmode, a.locktag,
         a.unique_query_id, a.unique_query, a.sample_time
    FROM gs_asp a
   WHERE a.sample_time >= CAST(''{{begin_time}}'' AS TIMESTAMP)
     AND a.sample_time <= CAST(''{{end_time}}'' AS TIMESTAMP)
     AND a.block_sessionid IS NOT NULL AND a.block_sessionid <> 0
), g AS (
  SELECT sessionid, block_sessionid,
         COALESCE(event, '''') AS event, COALESCE(lockmode, '''') AS lockmode,
         COALESCE(locktag, '''') AS locktag, unique_query_id,
         count(*) AS samples, min(sample_time) AS first_seen, max(sample_time) AS last_seen,
         max(substr(COALESCE(unique_query, ''''), 1, 300)) AS query
    FROM s
   GROUP BY sessionid, block_sessionid, COALESCE(event, ''''), COALESCE(lockmode, ''''),
            COALESCE(locktag, ''''), unique_query_id
), d AS (
  SELECT g.*, CASE WHEN g.locktag <> '''' THEN COALESCE(locktag_decode(g.locktag), '''') ELSE '''' END AS decoded
    FROM g
)
SELECT d.sessionid AS waiter_sessionid,
       d.block_sessionid AS holder_sessionid,
       d.event AS wait_event,
       d.lockmode AS waiter_mode,
       d.locktag AS locktag,
       d.decoded AS lock_decoded,
       COALESCE((SELECT n.nspname || ''.'' || c.relname
                   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE c.oid = CAST(NULLIF(substring(d.decoded from ''relation:([0-9]+)''), '''') AS oid)
                    AND substring(d.decoded from ''database:([0-9]+)'')
                        = (SELECT CAST(oid AS text) FROM pg_database WHERE datname = current_database())), '''') AS lock_object,
       d.unique_query_id AS waiter_sql_id,
       d.query AS waiter_query,
       d.samples AS samples,
       to_char(d.first_seen, ''YYYY-MM-DD HH24:MI:SS'') AS first_seen,
       to_char(d.last_seen, ''YYYY-MM-DD HH24:MI:SS'') AS last_seen
  FROM d
 ORDER BY d.samples DESC, d.sessionid
 LIMIT {{limit}};
', '[{"key":"begin_time","value":"","type":"DATETIME","autoAcquire":false},{"key":"end_time","value":"","type":"DATETIME","autoAcquire":false},{"key":"limit","value":"","type":"INTEGER","autoAcquire":false}]', 'AGENT', 1, '999999999', now(), '999999999', NULL, 0, NULL, 'ALL', uuid());

-- [lockwait.hist_sessions] 时段内阻塞链涉及的会话（只读落表的活跃会话采样 gs_asp）
--   读取：gs_asp（sessionid、state、event、unique_query_id、unique_query 前 300 字、application_name、client_addr、xact_start_time、sample_time）
--   用途：阻塞链上各会话最后一次被采到时的状态、应用、客户端与事务开始时间，用于说明根阻塞者是谁。替代 v1.5.4 的 lockwait.asp_sessions（去掉了读 ASP 内存视图的那一段，其余不变）。必须在 postgres 库执行。只读
INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, "extend", compliance_mode, uuid) VALUES (grmp.script_config_seq.nextval, 'SQL', 'lockwait.hist_sessions', 'postgres', 1, 'ALL', NULL, NULL, NULL, 'centralization', 'WITH s AS (
  SELECT a.sessionid, a.block_sessionid, a.state, a.event, a.unique_query_id, a.unique_query,
         a.application_name, a.client_addr, a.xact_start_time, a.sample_time
    FROM gs_asp a
   WHERE a.sample_time >= CAST(''{{begin_time}}'' AS TIMESTAMP)
     AND a.sample_time <= CAST(''{{end_time}}'' AS TIMESTAMP)
), w AS (
  SELECT sessionid, block_sessionid FROM s
   WHERE block_sessionid IS NOT NULL AND block_sessionid <> 0
), ids AS (
  SELECT sessionid AS sid FROM w UNION SELECT block_sessionid FROM w
), r AS (
  SELECT s.sessionid, s.state, s.event, s.unique_query_id, s.unique_query,
         s.application_name, s.client_addr, s.xact_start_time, s.sample_time,
         row_number() OVER (PARTITION BY s.sessionid ORDER BY s.sample_time DESC) AS rn,
         count(*) OVER (PARTITION BY s.sessionid) AS samples
    FROM s
   WHERE s.sessionid IN (SELECT sid FROM ids)
)
SELECT r.sessionid AS sessionid,
       COALESCE(r.state, '''') AS state,
       COALESCE(r.event, '''') AS last_event,
       r.unique_query_id AS sql_id,
       substr(COALESCE(r.unique_query, ''''), 1, 300) AS query,
       COALESCE(r.application_name, '''') AS application_name,
       COALESCE(host(r.client_addr), '''') AS client_addr,
       COALESCE(to_char(r.xact_start_time, ''YYYY-MM-DD HH24:MI:SS''), '''') AS xact_start,
       r.samples AS samples
  FROM r
 WHERE r.rn = 1
 ORDER BY r.sessionid
 LIMIT {{limit}};
', '[{"key":"begin_time","value":"","type":"DATETIME","autoAcquire":false},{"key":"end_time","value":"","type":"DATETIME","autoAcquire":false},{"key":"limit","value":"","type":"INTEGER","autoAcquire":false}]', 'AGENT', 1, '999999999', now(), '999999999', NULL, 0, NULL, 'ALL', uuid());

-- [lockwait.hist_status] 时段锁回溯的前提（只读落表的活跃会话采样 gs_asp）
--   读取：pg_settings（enable_asp、asp_sample_interval、asp_flush_rate、asp_retention_days、asp_flush_mode、asp_sample_num）、gs_asp（时段内样本数、最早与最新样本时间）
--   用途：判断某段时间能不能回看谁挡了谁：采样是否开启、保留几天、gs_asp 覆盖到哪一刻；最新落表样本之后那一段还在内存里、看不到，据此如实说明。替代 v1.5.4 的 lockwait.asp_status（那条同时读 ASP 内存视图，生产环境禁止查询，现场不要再登记）。必须在 postgres 库执行。只读
INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, "extend", compliance_mode, uuid) VALUES (grmp.script_config_seq.nextval, 'SQL', 'lockwait.hist_status', 'postgres', 1, 'ALL', NULL, NULL, NULL, 'centralization', 'WITH r AS (
  SELECT min(sample_time) AS lo, max(sample_time) AS hi FROM gs_asp
)
SELECT name AS item, setting AS value
  FROM pg_settings
 WHERE name IN (''enable_asp'', ''asp_sample_interval'', ''asp_flush_rate'', ''asp_retention_days'',
                ''asp_flush_mode'', ''asp_sample_num'')
UNION ALL
SELECT ''samples_in_window'', CAST(count(*) AS text)
  FROM gs_asp
 WHERE sample_time >= CAST(''{{begin_time}}'' AS TIMESTAMP)
   AND sample_time <= CAST(''{{end_time}}'' AS TIMESTAMP)
UNION ALL
SELECT ''table_first'', COALESCE(to_char(r.lo, ''YYYY-MM-DD HH24:MI:SS''), '''') FROM r
UNION ALL
SELECT ''table_last'', COALESCE(to_char(r.hi, ''YYYY-MM-DD HH24:MI:SS''), '''') FROM r
UNION ALL
SELECT ''now'', to_char(now(), ''YYYY-MM-DD HH24:MI:SS'');
', '[{"key":"begin_time","value":"","type":"DATETIME","autoAcquire":false},{"key":"end_time","value":"","type":"DATETIME","autoAcquire":false}]', 'AGENT', 1, '999999999', now(), '999999999', NULL, 0, NULL, 'ALL', uuid());

-- =====================================================================
-- 二、更新 1 条已有脚本（SQL 正文 / 参数定义 / 执行库）
-- =====================================================================

-- [health.wal_slots]
--   **多取两列 restart_lsn 原值与当前 WAL 位置,落后量只在 restart_lsn 有效时计算**:restart_lsn 为空、0/0 或 FFFFFFFF/FFFFFFFF (槽建了但还没保留过 WAL,备份软件的槽常见)时 lag_bytes 返回 NULL,不再算出「落后 -9223371932102290359B」「钉住约 196TB」 这类不可能的值(2026-12-01 现场反馈:备份软件建的复制槽被报成风险并给了删槽建议)。原先过滤掉 restart_lsn 为空的槽, 现在也列出(落后量为空,报告注明「保留位置无效、不是风险」);排序改为落后量从大到小、空值在后。只读。
UPDATE grmp.script_config
   SET script_content   = 'SELECT slot_name,
       COALESCE(slot_type,'''')            AS slot_type,
       COALESCE(database,'''')             AS database,
       active::text                      AS active,
       COALESCE(restart_lsn::text,'''')    AS restart_lsn,
       pg_current_xlog_location()::text  AS current_lsn,
       CASE WHEN restart_lsn::text LIKE ''%/%''
             AND upper(restart_lsn::text) NOT IN (''0/0'', ''FFFFFFFF/FFFFFFFF'')
            THEN pg_xlog_location_diff(pg_current_xlog_location(), restart_lsn)
       END                               AS lag_bytes
  FROM pg_replication_slots
 ORDER BY lag_bytes DESC NULLS LAST, slot_name;
',
       last_modify_user = '999999999',
       last_modify_time = now()
 WHERE script_name = 'health.wal_slots';

-- =====================================================================
-- 三、导入后自检
-- =====================================================================
-- 应为 133(登记过第四部分那 3 条、又没删除时多出这几条)：
--   SELECT count(*) FROM grmp.script_config WHERE scene = 'AGENT';
-- 新增的 3 条应全部在列：
--   SELECT script_name FROM grmp.script_config WHERE script_name IN ('lockwait.hist_pairs','lockwait.hist_sessions','lockwait.hist_status');
-- 更新应已生效（应返回 0 行；库编码为 UTF8 时 md5 与这里一致）：
--   SELECT c.script_name FROM grmp.script_config c
--     JOIN (VALUES
--     ('health.wal_slots', 'a6d449a594e5e94ad25a34048b3b7c00')) AS v(name, sum) ON c.script_name = v.name
--    WHERE md5(c.script_content) <> v.sum;
-- 参数定义也一起更新了的（应列出这些脚本、且 parameter_config 与 scripts.sql 里一致）：
--   SELECT script_name, parameter_config FROM grmp.script_config WHERE script_name IN ('-');
-- 执行库应与本版一致（appbusiness 应为 40 条，且都以 dbName 开头）：
--   SELECT count(*) FROM grmp.script_config WHERE scene = 'AGENT' AND database_type = 'appbusiness';
--   SELECT script_name FROM grmp.script_config WHERE scene = 'AGENT' AND database_type = 'appbusiness'
--      AND parameter_config NOT LIKE '[{"key":"dbName",%';     -- 应返回 0 行

-- =====================================================================
-- 四、本版不再使用的脚本（3 条，可选停用，默认不执行）
-- =====================================================================
--   [lockwait.asp_pairs] 读 ASP 内存视图(dbe_perf.local_active_session)。生产环境禁止查询这类视图(概率触发内存持续上涨直至主备倒换),v1.5.5 起技能不再调用,时段锁回看改由只读落表 gs_asp 的 lockwait.hist_* 完成
--   [lockwait.asp_sessions] 读 ASP 内存视图(dbe_perf.local_active_session)。生产环境禁止查询这类视图(概率触发内存持续上涨直至主备倒换),v1.5.5 起技能不再调用,时段锁回看改由只读落表 gs_asp 的 lockwait.hist_* 完成
--   [lockwait.asp_status] 读 ASP 内存视图(dbe_perf.local_active_session)。生产环境禁止查询这类视图(概率触发内存持续上涨直至主备倒换),v1.5.5 起技能不再调用,时段锁回看改由只读落表 gs_asp 的 lockwait.hist_* 完成
-- 现场没登记过这几条就什么都不用做。登记过的、确认要停用时，去掉下面两行行首的 "-- " 再执行
-- （只把 is_valid 置 0，不删记录；影响行数应等于实际登记过的条数）：
--   UPDATE grmp.script_config SET is_valid = 0, last_modify_user = '999999999', last_modify_time = now()
--    WHERE scene = 'AGENT' AND script_name IN ('lockwait.asp_pairs', 'lockwait.asp_sessions', 'lockwait.asp_status');
