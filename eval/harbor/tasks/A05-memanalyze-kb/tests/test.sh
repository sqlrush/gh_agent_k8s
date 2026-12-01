#!/usr/bin/env bash
# 共享验证器入口。正本 eval/harbor/lib/test.sh,bin/sync_lib.sh 同步到每道题的 tests/。
# Harbor 在智能体跑完后,于同一个容器里(verifier.environment_mode = shared)以容器默认用户执行它。
#   1. 从轨迹抽出最终回答 → /logs/verifier/answer.md、执行过的命令与输出 → evidence.md(评委读这两份);
#   2. rewardkit 跑 tests/ 下的 gates/(硬门槛)与 quality/(软检查 + 评委)→ reward.json / reward-details.json;
#   3. reward = gates 全过 ? quality : 0(gsdb_rk.finalize)。
# rewardkit 装在镜像的 /opt/rk(独立 venv),不用 uvx:容器里现装要出网,且与被测 Python 混在一起。
set -uo pipefail
RK=/opt/rk/bin/python
OUT=/logs/verifier
mkdir -p "$OUT"

"$RK" -I -c 'import sys; sys.path.insert(0, "/tests"); import gsdb_rk; print(gsdb_rk.final_answer(gsdb_rk.load_trajectory()))' \
  > "$OUT/answer.md" 2> "$OUT/answer.err" || echo "抽取最终回答失败,见 answer.err" >&2
# 评委的证据:执行过的命令与输出(不含技能说明书,见 gsdb_rk.evidence_text)
"$RK" -I -c 'import sys; sys.path.insert(0, "/tests"); import gsdb_rk; print(gsdb_rk.evidence_text(gsdb_rk.load_trajectory()))' \
  > "$OUT/evidence.md" 2>> "$OUT/answer.err" || echo "抽取证据失败,见 answer.err" >&2

"$RK" -m rewardkit /tests --workspace /data/workspace --output "$OUT/reward.json"
rc=$?
if [ $rc -ne 0 ] || [ ! -s "$OUT/reward.json" ]; then
  echo "rewardkit 失败(rc=$rc),不写 reward —— Harbor 会把这次判为验证器出错而不是 0 分" >&2
  exit $rc
fi
"$RK" -I -c 'import sys, json; sys.path.insert(0, "/tests"); import gsdb_rk; print(json.dumps(gsdb_rk.finalize(), ensure_ascii=False))'
