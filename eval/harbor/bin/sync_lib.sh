#!/usr/bin/env bash
# 把公共件(lib/test.sh、lib/*.py、env/db/baseline_*.sql)同步到每道题的 tests/。Harbor 只把题目自己的 tests/ 传进容器,
# 跨题共享只能复制;副本头上不改,改正本 lib/ 后重跑本脚本。run.sh 每次开跑前会自动调用。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
n=0
for t in "$ROOT"/tasks/*/; do
  [ -f "$t/task.toml" ] || continue
  mkdir -p "$t/tests"
  install -m 0755 "$ROOT/lib/test.sh" "$t/tests/test.sh"
  for f in "$ROOT"/lib/*.py "$ROOT"/env/db/baseline_*.sql; do install -m 0644 "$f" "$t/tests/$(basename "$f")"; done
  n=$((n + 1))
done
echo "已同步公共件到 $n 道题"
