#!/usr/bin/env bash
# 录 GRMP 回放 mock 的列结构基线(只当列结构参照,不当数据用)。在装了 docker 的主机上跑:
#   bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh                     # 全部重录
#   bash agent/grmp_middleware/grmp_mock/replay/baseline/run.sh --only wdr.top_sql  # 参数原样传给 record.py
# 流程:建一次性网络与 openGauss 容器(端口只绑 127.0.0.1)→ setup.sql 建业务库 coredb → 用运行时镜像起临时容器、
# 挂上本仓库的 agent/ 跑 record.py(造负载 / WDR 快照 / 锁等待 → 逐条执行白名单脚本 → 写 JSON 与 _summary.md)
# → 无论成败都按名字删掉这两个容器和网络。口令每次随机生成,只经环境变量传给容器,不打印、不落盘。
set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
AGENT=$(cd "$HERE/../../../.." && pwd)
REL=${HERE#"$AGENT"/}
NET=${RB_NET:-replay-baseline-net}
DB=${RB_DB:-replay-baseline-og}
REC=${RB_REC:-replay-baseline-rec}
OG_IMAGE=${RB_OG_IMAGE:-enmotech/opengauss-lite:5.0.3}
RT_IMAGE=${RB_RT_IMAGE:-gaussdb-agent-runtime:agent-v1.6.0-oc1.18.27}
HOST_PORT=${RB_HOST_PORT:-15499}
OG_ENV=(-e GAUSSHOME=/usr/local/opengauss -e PATH=/usr/local/opengauss/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
        -e LD_LIBRARY_PATH=/usr/local/opengauss/lib:/scws/lib)

# 与评测环境(eval/harbor/env/compose/services.yaml)同一套审计 / WDR / 超时参数,另外:
#   track_stmt_stat_level L1,L1  全量 SQL 进 statement_history(带执行计划)
#   asp_*                        ASP 样本每秒采、尽快落表 gs_asp(锁回溯类脚本读它)
#   resource_track_*             资源监控跟踪所有语句(算子级),结束的也进历史视图
#   track_functions all          存储过程统计(topproc)
#   autovacuum_naptime 10s       自动清理尽快跑起来(setup.sql 里给它留了活)
PG_CONF='audit_dml_state = 1\naudit_dml_state_select = 1\nenable_wdr_snapshot = on\ninstr_unique_sql_count = 5000'
PG_CONF+='\nshared_buffers = 256MB\nsession_timeout = 0\nlockwait_timeout = 1800000\nupdate_lockwait_timeout = 1800000'
PG_CONF+="\ntrack_stmt_stat_level = 'L1,L1'\nasp_sample_num = 10\nasp_flush_rate = 1\nasp_sample_interval = 1"
PG_CONF+="\ntrack_functions = all\nenable_resource_track = on\nresource_track_level = 'operator'"
PG_CONF+='\nresource_track_cost = 10\nresource_track_duration = 0\nenable_resource_record = on\nmax_prepared_transactions = 10'
PG_CONF+='\nautovacuum_naptime = 10s'

cleanup() {
  docker rm -f "$REC" "$DB" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

gsql_omm() { docker exec -u omm "${OG_ENV[@]}" "$DB" gsql -U omm "$@"; }

# 满足镜像的口令复杂度:大小写字母、数字、特殊字符,8 位以上
RB_DB_PASSWORD="Rb#$(openssl rand -hex 12)Z9"
export RB_DB_PASSWORD GS_PASSWORD="$RB_DB_PASSWORD"

echo "run.sh: 起 $DB($OG_IMAGE,127.0.0.1:$HOST_PORT)"
docker network create "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -p "127.0.0.1:$HOST_PORT:5432" --shm-size 512m --memory 3g \
  -e GS_PASSWORD -e TZ=Asia/Shanghai -e OTHER_PG_CONF="$PG_CONF" "$OG_IMAGE" >/dev/null

# 镜像初始化时会先起一个临时实例,能连上不等于初始化完了:先等入口脚本说完成,再等正式实例能连
for _ in $(seq 1 240); do
  docker logs "$DB" 2>&1 | grep -qE "init process complete|Skipping initialization" && break
  [ "$(docker inspect -f '{{.State.Running}}' "$DB")" = true ] || { docker logs --tail 30 "$DB" >&2; exit 1; }
  sleep 1
done
for _ in $(seq 1 120); do
  gsql_omm -d postgres -c "select 1" >/dev/null 2>&1 && break
  sleep 1
done
gsql_omm -d postgres -c "select 1" >/dev/null

echo "run.sh: 建业务库 coredb"
docker exec -i -u omm "${OG_ENV[@]}" "$DB" gsql -U omm -d postgres -v ON_ERROR_STOP=1 -q < "$HERE/setup.sql"
# 执行账号 gaussdb 的权限与 og5 一致(系统管理员 + 监控管理员)
gsql_omm -d postgres -q -c "alter role gaussdb sysadmin monadmin"

echo "run.sh: 用 $RT_IMAGE 跑 record.py"
docker run --rm --name "$REC" --network "$NET" -e RB_DB_PASSWORD -e TZ=Asia/Shanghai \
  -v "$AGENT:/agent" -w /agent --entrypoint python3 "$RT_IMAGE" \
  "/agent/$REL/record.py" --host "$DB" --port 5432 --user gaussdb "$@"
echo "run.sh: 完成,结果在 $HERE"
