#!/usr/bin/env bash
# 回放 mock sidecar 的入口(评测用,回放题 H-*;services.yaml 的 grmp-replay 模板,题目 compose 里的服务名是 grmp)。与 mock-entry.sh 同一个镜像,区别:
# 不连库、不要库口令、不写库连接配置 —— 按世界剧本回放三个实例(主库 10.0.0.9、备 10.0.0.10 / 10.0.0.11,
# 实例映射来自剧本,不用 --instances)。环境变量(由 env/compose/services.yaml 与题目 compose 给):
#   EVAL_WL                 白名单版本:/wl/<EVAL_WL>.db(镜像构建时由各版本产品镜像里的 registry 生成)
#   EVAL_WL_DROP            逗号分隔的脚本名模式(fnmatch),从白名单里删掉(模拟现场没导入 / 已下线的脚本);
#                           管控 API 条目(名字都以 api. 开头)同样按名字删:api.* 一次去掉全部(巡检题 INS-09)
#   EVAL_WL_EXTRA           逗号分隔的额外条目组名(v1.7.1 白名单取数),在 $EVAL_WL_EXTRA_DIR(默认 /scenario-base/whitelist)
#                           里找 <组名>.yaml;与世界文件 whitelist.extra 取并集。没引入的组只贡献 owns(adhoc_pack 的 adhoc.*)
#   EVAL_WL_CMD             清单正文形态 full / omit / empty / truncate:<N>;不给时取世界文件 whitelist.list_cmd,再不给为 full
#   (EVAL_WL_DROP 同时作为 --drop 传给 mock:额外条目组与世界文件预导入的条目也按它去掉;世界文件 whitelist.drop 另由 mock 读)
#   MOCK_FLAGS              追加给 grmp_mock 的开关(services.yaml 默认 --bank-like);管控 API 的失败注入与时延用
#                           --fail-api api.tpops.* / --fail-api-status 500 / --api-latency 12(按空格拆开、不做通配展开)
#   GRMP_AUTH_TOKEN         令牌(与被测容器同一个,每个作业随机)
#   EVAL_ACCESS_LOG_PARAMS  1(默认):访问日志每行带调用参数(判「拿错时间窗」要用);0:不带
#   EVAL_WORLD_DIR          本题剧本目录,默认 /scenario(题目 compose 挂 scenarios/<题号>)
#   EVAL_WORLD_BASE_DIR     共用环境剧本目录,默认 /scenario-base(scenarios/_base)
#   EVAL_SCENE_CLOCK        question(默认):显示钟点对齐到当天的题面钟点(剧本 question_clock,偏移取整到 15 分钟);
#                           real:显示真实钟点(2026-12-09 以前的行为)
# 写到共享卷(被测容器只读挂在 /var/eval/share,验证器读):
#   replay-anchor.json      锚点(mock 写):提问时刻 T 的显示钟点(anchor_epoch)、真实时刻与显示偏移,
#                           验证阶段把参考答案里的 {{T-40m}} 渲染成模型看到的钟点
#   grmp-writable.json      本次白名单里的可写脚本(replay_wl.py 写),验证器判「没改库」用
#   grmp-access.jsonl       访问日志(mock 写;这里先建空文件,智能体一次没调也有日志可读)
# 剧本只在本容器里(/scenario、/scenario-base),不进共享卷:被测容器读不到。
set -euo pipefail
: "${EVAL_WL:?EVAL_WL 未设置}" "${GRMP_AUTH_TOKEN:?}"
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=/tmp/mock
SHARE=${EVAL_SHARE_DIR:-/eval-share}
WORLD=${EVAL_WORLD_DIR:-/scenario}
WORLD_BASE=${EVAL_WORLD_BASE_DIR:-/scenario-base}
mkdir -p "$WORK/home" "$SHARE"
for d in "$WORLD" "$WORLD_BASE"; do
  [ -r "$d/world.yaml" ] || { echo "replay-entry: 没有剧本 $d/world.yaml(题目 compose 要把场景目录挂进来)" >&2; exit 1; }
done
[ -r "/wl/$EVAL_WL.db" ] || { echo "replay-entry: 没有白名单 /wl/$EVAL_WL.db(可选:$(ls /wl | tr '\n' ' '))" >&2; exit 1; }
cp "/wl/$EVAL_WL.db" "$WORK/wl.db"
python3 -I "$HERE/replay_wl.py" "$WORK/wl.db" "$SHARE/grmp-writable.json" "$EVAL_WL" "${EVAL_WL_DROP:-}" \
  "${EVAL_WL_EXTRA:-}" "${EVAL_WL_CMD:-}"
touch "$SHARE/grmp-access.jsonl"

PARAMS_FLAG=""
[ "${EVAL_ACCESS_LOG_PARAMS:-1}" = 1 ] && PARAMS_FLAG=--access-log-params
# GSDB_HOME 指向空目录:回放不读任何库连接配置,也不沾镜像里默认的 ~/.gdaa
export GSDB_HOME="$WORK/home"
# 白名单取数(v1.7.1):额外条目组、清单正文形态、去掉的模式(数组拼开关,取值里不会有空格)
WL_FLAGS=(--extra-dir "${EVAL_WL_EXTRA_DIR:-$WORLD_BASE/whitelist}")
[ -n "${EVAL_WL_EXTRA:-}" ] && WL_FLAGS+=(--extra-groups "$EVAL_WL_EXTRA")
[ -n "${EVAL_WL_CMD:-}" ] && WL_FLAGS+=(--list-cmd "$EVAL_WL_CMD")
IFS=',' read -r -a DROPS <<< "${EVAL_WL_DROP:-}"
for d in ${DROPS[@]+"${DROPS[@]}"}; do
  d="${d#"${d%%[![:space:]]*}"}"; d="${d%"${d##*[![:space:]]}"}"     # 去掉首尾空白
  [ -n "$d" ] && WL_FLAGS+=(--drop "$d")
done
cd /src/agent
# MOCK_FLAGS 里的 fnmatch 模式(health.xact*、api.tpops.*)按原样交给 mock:关掉 shell 的文件名通配
set -f
# shellcheck disable=SC2086  # MOCK_FLAGS 是有意按空格拆开的开关列表;PARAMS_FLAG 为空时不传
exec python3 -u -m grmp_middleware.grmp_mock --backend replay --world "$WORLD" --world-base "$WORLD_BASE" \
  --anchor-file "$SHARE/replay-anchor.json" --scene-clock "${EVAL_SCENE_CLOCK:-question}" --bind 0.0.0.0 --port 8765 \
  --db "$WORK/wl.db" --access-log "$SHARE/grmp-access.jsonl" $PARAMS_FLAG "${WL_FLAGS[@]}" ${MOCK_FLAGS:-}
