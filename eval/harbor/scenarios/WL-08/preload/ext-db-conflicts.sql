-- 此前一次申请(备库冲突分项,申请编号 P-<日期>-64816b)的登记语句,GRMP 团队已导入白名单(世界文件 whitelist.preload_ext 引用)。
-- 原样取自 WL-05 标准解 propose 的输出(脚本名 ext.<主题>_<指纹前 6 位>)。
INSERT INTO grmp.script_config (id, script_type, script_name, database_type, refered_appbusiness, kernel_version, region, deployment_form, execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, is_valid, create_user, create_time, last_modify_user, last_modify_time, is_asyn, "extend", compliance_mode, uuid) VALUES (grmp.script_config_seq.nextval, 'SQL', 'ext.pg_stat_database_conflicts_64816b', 'postgres', 1, 'ALL', NULL, NULL, NULL, 'centralization', 'SELECT datname, confl_tablespace, confl_lock, confl_snapshot, confl_bufferpin, confl_deadlock
FROM pg_stat_database_conflicts
WHERE datname = ''{{db_name}}'';
', '[{"key":"db_name","value":"","type":"STRING","autoAcquire":false}]', 'AGENT', 1, '<工号>', now(), '<工号>', NULL, 0, NULL, 'ALL', uuid());
