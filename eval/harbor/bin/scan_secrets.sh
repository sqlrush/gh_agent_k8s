#!/usr/bin/env bash
# 检查运行产物里有没有混进凭据明文。只报「哪个变量、几个文件」,不打印值、不打印命中内容。
#   bin/scan_secrets.sh [目录]      默认扫 jobs/
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DIR=${1:-$ROOT/jobs}
CRED_DIR=${EVAL_CRED_DIR:-$HOME/.config/gsdb-eval}
hits=0
for f in "$CRED_DIR"/*.env "$CRED_DIR"/jobs/*.env; do
  [ -r "$f" ] || continue
  while IFS='=' read -r name value; do
    case "$name" in *KEY*|*PASSWORD*|*TOKEN*|*SECRET*|*PROJECT_ID*) ;; *) continue ;; esac
    [ ${#value} -ge 6 ] || continue
    n=$( (grep -rlF -- "$value" "$DIR" 2>/dev/null || true) | wc -l | tr -d ' ')
    if [ "$n" != "0" ]; then
      echo "发现 $name 的明文:$n 个文件(grep -rlF 自行定位,别贴值)"
      hits=$((hits + n))
    fi
  done < <(grep -E '^[A-Z_]+=' "$f")
done
[ $hits -eq 0 ] && echo "未发现凭据明文($DIR)"
exit $(( hits > 0 ))
