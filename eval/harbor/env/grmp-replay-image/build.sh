#!/usr/bin/env bash
# 构建 GRMP 回放 mock 交付镜像(回放引擎 + 正式回放题的场景剧本与题面 + 交付白名单;不带参考答案、门槛与标准解):
#   bash eval/harbor/env/grmp-replay-image/build.sh [镜像标签]        默认 gsdb-grmp-replay:agent-v1.6.1-r2
# 环境变量:
#   SRC        取代码、剧本与交付白名单 DML(docs/delivery/scripts.sql、scripts-api.sql)的仓库根
#              (默认本脚本所在的仓库;代码冻结后指向冻结的那份检出)
#   PRODUCT    产品镜像:Python 运行时与 registry(/opt/agent/config/opencode/skills/scripts/registry,
#              一致性检查与白名单只读标记用)的来源
#   WL_NAME    白名单版本名(默认 v1.6.1)
#   SELFCHECK  1(默认):构建后在镜像里跑全部题的一致性检查;0:跳过
#   WL_API     1(默认):白名单带管控 API 登记(docs/delivery/scripts-api.sql,缺了就失败);
#              0:不带(1.7.0 以前的检出,本来就没有 API 登记)
# 不覆盖已有标签。构建后自检:list 的题数、镜像里搜开发路径与内部代号、一致性检查。
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC=${SRC:-$(cd "$HERE/../../../.." && pwd)}
TAG=${1:-gsdb-grmp-replay:agent-v1.6.1-r2}
PRODUCT=${PRODUCT:-gaussdb-agent-runtime:agent-v1.6.1-oc1.18.27}
WL_NAME=${WL_NAME:-v1.6.1}
VERSION=${TAG##*:}
FORBIDDEN='/Users/|sqlrush|gh_agent|eval/harbor|/tmp/ovl|/workspace/sqlrush'

if docker image inspect "$TAG" >/dev/null 2>&1; then
  echo "已有镜像 $TAG,不覆盖(换个标签)" >&2; exit 1
fi
docker image inspect "$PRODUCT" >/dev/null 2>&1 || { echo "本机没有产品镜像 $PRODUCT" >&2; exit 1; }
ctx=$(mktemp -d "${TMPDIR:-/tmp}/grmp-replay-ctx.XXXXXX")
cid=""
trap 'rm -rf "$ctx"; [ -z "$cid" ] || docker rm "$cid" >/dev/null 2>&1 || true' EXIT

# 1. 引擎、剧本(去注释)、题面:用产品镜像的 Python 跑 pack.py(要 PyYAML),仓库只读挂进去
NO_API=()
[ "${WL_API:-1}" = 1 ] || NO_API=(--no-api)
docker run --rm --user root --network none -v "$SRC:/src:ro" -v "$HERE:/pack:ro" -v "$ctx:/out" \
  --entrypoint python3 "$PRODUCT" -I /pack/pack.py --src /src --out /out --version "$VERSION" ${NO_API[@]+"${NO_API[@]}"}
# 2. 产品镜像里的 registry(docker create 只建不启动);白名单本身在 Dockerfile 里按交付 DML 导入
mkdir -p "$ctx/opt/engine/scripts"
cid=$(docker create "$PRODUCT")
docker cp "$cid:/opt/agent/config/opencode/skills/scripts/registry" "$ctx/opt/engine/scripts/registry" >/dev/null
docker rm "$cid" >/dev/null && cid=""
find "$ctx" -name __pycache__ -prune -exec rm -rf {} +
cp "$HERE/Dockerfile" "$ctx/Dockerfile"
# 3. 构建
docker build --build-arg PY_BASE="$PRODUCT" --build-arg WL_NAME="$WL_NAME" --build-arg VERSION="$VERSION" -t "$TAG" "$ctx"

# 4. 自检
n=$(docker run --rm "$TAG" list | grep -cE '^[A-Z]+-[0-9]+ ')
echo "自检:list 列出 $n 道题"
if docker run --rm --entrypoint grep "$TAG" -rlE "$FORBIDDEN" /opt/grmp-replay; then
  echo "自检失败:镜像里有开发路径或内部代号(上面列的文件)" >&2; exit 1
fi
echo "自检:/opt/grmp-replay 里没有开发路径与内部代号"
docker run --rm --entrypoint python3 "$TAG" -c 'import glob, sqlite3
db = glob.glob("/opt/grmp-replay/wl/*.db")[0]
rows = dict(sqlite3.connect(db).execute("SELECT script_type, count(*) FROM script_config GROUP BY script_type"))
print("自检:白名单 SQL 脚本 %d 条、管控 API %d 条" % (rows.get("SQL", 0), rows.get("API", 0)))'
if [ "${SELFCHECK:-1}" = 1 ]; then
  docker run --rm "$TAG" selfcheck
fi
echo "已构建 $TAG(代码、剧本与白名单 $WL_NAME 的交付 DML 取自 $SRC;运行时与 registry 取自 $PRODUCT)"
