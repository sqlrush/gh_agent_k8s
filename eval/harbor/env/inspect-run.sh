#!/usr/bin/env bash
# 巡检题(H-INS-*,v1.7.0)的发题入口。Harbor 的巡检智能体(agents/inspect_opencode.py)在被测容器里以 agent 身份执行:
#
#   /opt/eval/inspect-run.sh '<题面>'        题面 = 场景 trigger.json 原文(时刻写 {{T-10m}} / {{D0}},见 gsdb_inspect_trigger.py)
#
# stdout 只有 opencode 的 JSON 事件流(Harbor 照常 tee 成 opencode.txt、转成轨迹);本脚本的说明写 stderr 与 $LOGS/inspect-run.log。
#   1. 渲染:按回放锚点($EVAL_REPLAY_ANCHOR,默认 /var/eval/share/replay-anchor.json)把占位符渲染成东八区绝对时刻,
#      写 $LOGS/inspect-trigger.json —— 发出去的就是它,判分拿它核对 NAS 上的 trigger.json 与 ref 回填;
#   2. 起服务(已在跑就不动):opencode serve(127.0.0.1:$OPENCODE_PORT,默认 4096)与落盘守护进程 inspect-archiver
#      (127.0.0.1:4093),巡检相关的环境变量与镜像 entrypoint 的巡检分支同名同义(INSPECT_HOME / INSPECT_WORK / INSPECT_NAS)。
#      放在这里而不在容器入口:opencode 配置是 Harbor 开跑时才写进 ~/.config/opencode 的,serve 要在它之后起;
#      XDG_DATA_HOME 沿用 Harbor 给的(/logs/agent/opencode/xdg-data),会话库落在验证器读的老位置。
#      评测里不起过滤层(4097,它的契约另有冒烟);opencode 只听 127.0.0.1、不设口令;
#   3. 发题:<报文> | opencode run --attach http://127.0.0.1:$OPENCODE_PORT --agent inspector --format json [--title <ref>]
#      (报文走标准输入:放在参数里 opencode 会给带空格的消息加引号,会话里成了 JSON 字符串);
#      会话标题取报文的 ref(落盘子文件夹名里的「会话标题」一段),没有 ref 就不传(opencode 给默认标题,命名时省掉);
#   4. 等收尾(gsdb_inspect_session.py follow):opencode run 在会话第一次空闲就退出,收尾时智能体可能再写一轮。按部署说明
#      的「判断结束」规则(最后一条助手消息 time.completed 有值、正文末行是状态注释、隔 $INSPECT_SETTLE_S 秒(默认 5)
#      再取一次条数不变)再取会话消息,把事件流里没有的步骤补打到标准输出,Harbor 转出的轨迹才是最终结果;最多等
#      $INSPECT_FOLLOW_S 秒(默认 180)。最后一条是「已中止」的错误(超时兜底)时不等,结论以 NAS 为准;
#   5. 等落盘:按会话号(会话 ID 后 6 位)在 $INSPECT_NAS/<日期>/ 下等子文件夹出现,最多 $INSPECT_ARCHIVE_WAIT_S 秒(默认 90;
#      落盘守护进程在会话空闲 5 秒后落盘,另每 30 秒补账),结果写 $LOGS/inspect-run.json(会话、子文件夹、工作目录、
#      收尾结局;判分按其中的工作目录找 status.json)。等不到不算本脚本失败:判分的落盘门槛会如实判不过。
# 退出码:渲染失败、服务起不来为 1;否则是 opencode run 的退出码。
# 脚本退出时不能有任何进程握着它的标准输出 / 标准错误(发题命令是 `inspect-run.sh … 2>&1 | tee`,管道不关 docker exec 就不返回):
# 常驻服务经 start_bg 整组改到 $LOGS/inspect-{serve,archiver}.log,opencode run 的标准错误进 $LOGS/inspect-opencode-run.log。
set -euo pipefail
TEMPLATE=${1:?用法:inspect-run.sh '<触发报文模板>'}
HERE=$(cd "$(dirname "$0")" && pwd)
LOGS=${EVAL_AGENT_LOGS:-/logs/agent}
ANCHOR=${EVAL_REPLAY_ANCHOR:-/var/eval/share/replay-anchor.json}
PORT=${OPENCODE_PORT:-4096}
OC_URL=http://127.0.0.1:$PORT
ARC_LISTEN=${INSPECT_ARCHIVER_LISTEN:-127.0.0.1:4093}
WAIT_S=${INSPECT_ARCHIVE_WAIT_S:-90}
FOLLOW_S=${INSPECT_FOLLOW_S:-180}
SETTLE_S=${INSPECT_SETTLE_S:-5}
RUN_DIR=${WORKSPACE:-/data/workspace}
export INSPECT_HOME=${INSPECT_HOME:-/var/lib/gsdb}
export INSPECT_WORK=${INSPECT_WORK:-$INSPECT_HOME/inspect}
export INSPECT_NAS=${INSPECT_NAS:-/nas/inspect}
export INSPECT_OPENCODE_URL=$OC_URL INSPECT_ARCHIVER_LISTEN=$ARC_LISTEN
TRIGGER_PY=(python3 -I "$HERE/gsdb_inspect_trigger.py")
SESSION_PY=(python3 -I "$HERE/gsdb_inspect_session.py")
SENT=$LOGS/inspect-trigger.json
mkdir -p "$LOGS" "$INSPECT_WORK"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

log() { printf 'inspect-run: %s\n' "$*" | tee -a "$LOGS/inspect-run.log" >&2; }
healthy() { curl -fsS -m 2 -o /dev/null "$1" 2>/dev/null; }
wait_healthy() {  # wait_healthy <地址> <秒>
  local i
  for i in $(seq 1 "$2"); do healthy "$1" && return 0; sleep 1; done
  return 1
}
start_bg() {  # start_bg <日志名> <命令…>:常驻服务脱离本进程的输出与会话,docker exec 不会等它
  # 重定向要加在整个后台子 shell 上,子 shell 再 exec 成服务本身:不能写成 (cd … && cmd >> log … &) ——
  # 那样后台跑的是整个「cd && cmd」列表,bash 为它分出的子 shell 留着原来的标准输出(发题命令的管道),
  # 一直等着服务进程,外层 tee 收不到 EOF,docker exec 就不返回(v1.7.0-rc2 真模型试跑实测,见 README 已知坑 22)
  local name=$1
  shift
  ( (cd "$RUN_DIR" && exec setsid nohup "$@") >> "$LOGS/inspect-$name.log" 2>&1 < /dev/null & )
}

# ---- 1. 渲染
printf '%s' "$TEMPLATE" > "$TMP/template.json"
if ! "${TRIGGER_PY[@]}" render --anchor "$ANCHOR" --template "$TMP/template.json" --out "$SENT"; then
  log "触发报文渲染失败(锚点 $ANCHOR),不发题"
  exit 1
fi

# ---- 2. 起服务
if ! healthy "$OC_URL/global/health"; then
  start_bg serve opencode serve --hostname 127.0.0.1 --port "$PORT"
  wait_healthy "$OC_URL/global/health" 60 || { log "opencode serve 60 秒内没起来(见 $LOGS/inspect-serve.log)"; exit 1; }
fi
if ! healthy "http://$ARC_LISTEN/health"; then
  start_bg archiver python3 /opt/agent/podctl.py serve-inspect-archiver
  wait_healthy "http://$ARC_LISTEN/health" 30 || { log "落盘守护进程 30 秒内没就绪(见 $LOGS/inspect-archiver.log)"; exit 1; }
fi

# ---- 3. 发题
TITLE=$("${TRIGGER_PY[@]}" title "$SENT")
ARGS=(run --attach "$OC_URL" --agent inspector --format json --thinking)
[ -n "$TITLE" ] && ARGS+=(--title "$TITLE")
[ -n "${INSPECT_RUN_MODEL:-}" ] && ARGS+=(--model "$INSPECT_RUN_MODEL")
log "发题:会话标题 ${TITLE:-(不传)}"
set +e
# 报文从标准输入给 opencode run(去掉结尾换行):放在命令行参数里时,opencode run 会把带空格的消息整个加上引号再发,
# 会话里存成 JSON 字符串而不是报文本身(v1.7.0-rc3 实测),插件注入、巡检编排与落盘守护进程都认不出报文。
# opencode run 的标准错误单独进日志:它(或它拉起的子进程)不握发题命令的管道;失败时把末尾几行转述到标准错误
(cd "$RUN_DIR" && printf '%s' "$(cat "$SENT")" | opencode "${ARGS[@]}" 2>> "$LOGS/inspect-opencode-run.log") \
  | tee "$TMP/events.jsonl"
RC=${PIPESTATUS[0]}
set -e
if [ "$RC" -ne 0 ]; then
  log "opencode run 退出码 $RC,标准错误末尾:$(tail -n 5 "$LOGS/inspect-opencode-run.log" 2>/dev/null | tr '\n' ' ')"
fi

# ---- 4. 等收尾(补打的事件走标准输出,与 run 的事件流一起进 opencode.txt)
SID=$("${TRIGGER_PY[@]}" session "$TMP/events.jsonl")
echo '{}' > "$TMP/follow.json"
if [ -n "$SID" ] && ! "${SESSION_PY[@]}" follow --url "$OC_URL" --session "$SID" --events "$TMP/events.jsonl" \
    --timeout "$FOLLOW_S" --settle "$SETTLE_S" --record "$TMP/follow.json" 2>> "$LOGS/inspect-run.log"; then
  log "等收尾出错(见 $LOGS/inspect-run.log),轨迹可能停在中间态"
fi

# ---- 5. 等落盘
FOLDER=""
if [ -z "$SID" ]; then
  log "事件流里没有会话 ID(opencode run 退出码 $RC),不等收尾与落盘"
elif ! FOLDER=$("${TRIGGER_PY[@]}" wait-folder --nas "$INSPECT_NAS" --session "$SID" --timeout "$WAIT_S"); then
  log "等了 $WAIT_S 秒,$INSPECT_NAS 下还没有会话 $SID 的子文件夹(见 $LOGS/inspect-archiver.log)"
fi
python3 -I -c 'import json, sys
follow = json.load(open(sys.argv[5], encoding="utf-8"))
print(json.dumps({"session_id": sys.argv[1], "folder": sys.argv[2], "opencode_rc": int(sys.argv[3]), "work": sys.argv[4],
                  "settle": follow.get("settle", ""), "appended": follow.get("appended", 0)}, ensure_ascii=False))' \
  "$SID" "$FOLDER" "$RC" "$INSPECT_WORK" "$TMP/follow.json" > "$LOGS/inspect-run.json"
log "会话 ${SID:-无},落盘 ${FOLDER:-无},opencode run 退出码 $RC(收尾结局见 inspect-run.json)"
exit "$RC"
