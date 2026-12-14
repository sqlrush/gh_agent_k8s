#!/usr/bin/env bash
# 构建评测用的全部镜像(在 Mac / OrbStack 上跑):
#   gsdb-eval-runtime:<版本>    被测(诊断环境):产品 runtime 镜像 + 评测外壳(env/Dockerfile),每个被测版本一个
#   gsdb-eval-kbimport:<版本>   被测(知识库导入环境):产品 kb-import 镜像 + 同一套评测外壳
#   gsdb-eval-inspect:<版本>    被测(巡检,v1.7.0):产品 inspect 镜像 + 同一套评测外壳(只按需单建,不在 all 里)
#   gsdb-eval-og:5.0.3 / 7.0.0  一次性 openGauss(env/db/,支持 5.0.3 与 7.0.0 双版本)
#   gsdb-eval-grmp:latest       grmp_mock sidecar + 各版本白名单(env/grmp/,代码取自仓库 agent/)
#
#   env/build.sh                      全部
#   env/build.sh runtime v1.5.6-rc1   只建某个版本的诊断环境被测镜像
#   env/build.sh kbimport v1.5.6-rc1  只建某个版本的导入环境被测镜像
#   env/build.sh inspect v1.7.0       只建某个版本的巡检被测镜像(产品镜像 gaussdb-agent-inspect:agent-<版本>-oc1.18.27)
#   env/build.sh og [5.0.3|7.0.0|all] 只建数据库 sidecar(默认同时建本机已有的 5.0.3 / 7.0.0)
#   env/build.sh grmp                 只建 grmp sidecar
#   env/build.sh runtime-ws           评测用叠加镜像 gsdb-eval-runtime:$WS_TAG(默认 v1.6.1-ws):gsdb-eval-runtime:$WS_BASE
#                                     + 工作区里与产品镜像有差异的诊断链路文件(env/overlay_ws.py 比对,env/Dockerfile.ws161)。
#                                     只用于 Harbor 评测,不是发布物;先 env/build.sh runtime $WS_BASE
#   env/build.sh grmp-replay          回放题用的 grmp 镜像 $GRMP_REPLAY_TAG(默认 gsdb-eval-grmp:replay-v1.6.1),不动 :latest;
#                                     白名单两份:$WS_TAG = 工作区 agent/scripts/registry(与叠加镜像的技能一致)、$WS_BASE = 产品镜像
#   env/build.sh grmp-replay-dml      同上,但白名单按交付 DML 导入,只这一份,名字 $WL_NAME(默认 v1.6.1):先 docs/delivery/scripts.sql,
#                                     再 scripts-api.sql(v1.7.0 管控 API 登记,id 接着编号;缺了就失败,1.7.0 以前的检出设 WL_API=0);
#                                     代码与 DML 取 $SRC(默认本仓库,冻结后指向冻结检出),Python 取 v1.6.1 产品镜像($DML_PY_VERSION)
#   后三个子命令的目标标签已存在时直接退出,不覆盖。
#
# 产品镜像名按约定拼:gaussdb-agent-<runtime|kb-import>:agent-<版本>-oc1.18.27(OC_TAG 可改)。
# 新增被测版本:ALL_VERSIONS(诊断,mock 白名单也按它取)/ KB_VERSIONS(导入)加一项,再 env/build.sh grmp 重建白名单。
# EVAL_BUILD_PROXY:构建期下载 get-pip / PyPI 用的代理(容器里看宿主机代理是 host.docker.internal)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
PROXY=${EVAL_BUILD_PROXY-http://host.docker.internal:1082}
OC_TAG=${OC_TAG:-oc1.18.27}
# v1.5.5-rc1 的产品镜像本机已清掉,不再列
ALL_VERSIONS="v1.5.4 v1.5.5-rc3 v1.5.5-rc4 v1.5.5 v1.5.6-rc1 v1.5.7 v1.5.8 v1.5.9 v1.6.0-dev"
KB_VERSIONS="v1.5.5 v1.5.6-rc2 v1.5.6 v1.5.7 v1.5.8 v1.5.9 v1.6.0-dev"

base_of() {  # base_of <runtime|kb-import> <版本>
  case "$2" in
    v[0-9]*.[0-9]*.[0-9]*) echo "gaussdb-agent-$1:agent-$2-$OC_TAG" ;;
    *) echo "版本要写成 vX.Y.Z 或 vX.Y.Z-rcN:$2" >&2; return 1 ;;
  esac
}

need_image() { docker image inspect "$1" >/dev/null 2>&1 || { echo "本机没有镜像 $1" >&2; exit 1; }; }

# 本机已有带 /opt/rk 的评测镜像就直接拷它的验证器 venv(RK_SOURCE),不再经代理现装。
# 只挑与本机 docker 同架构的:另一种架构的(如 arm64 Mac 上的 *-amd64)docker run 靠转译能跑通检查,
# 但构建时 FROM 只找本机架构,会报 no match for platform in manifest(2026-12-12 实测)。
rk_source() {
  local img arch
  arch=$(docker version --format '{{.Server.Arch}}' 2>/dev/null)
  for img in $(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^gsdb-eval-(runtime|kbimport|inspect):'); do
    [ -z "$arch" ] || [ "$(docker image inspect --format '{{.Architecture}}' "$img" 2>/dev/null)" = "$arch" ] || continue
    if docker run --rm --entrypoint test "$img" -x /opt/rk/bin/python 2>/dev/null; then echo "$img"; return 0; fi
  done
}

build_eval() {  # build_eval <runtime|kbimport|inspect> <版本>
  local kind=$1 v=$2 product base title rk
  case "$kind" in
    runtime) product=runtime ;;
    kbimport) product=kb-import ;;
    inspect) product=inspect ;;
    *) echo "不认识的镜像类型 $kind" >&2; exit 2 ;;
  esac
  base=$(base_of "$product" "$v")
  need_image "$base"
  title="gsdb-eval-$kind"
  rk=$(rk_source || true)
  local rk_args=()
  [ -n "$rk" ] && [ "$rk" != "$title:$v" ] && rk_args=(--build-arg RK_SOURCE="$rk")
  docker build --build-arg BASE_IMAGE="$base" --build-arg EVAL_TITLE="$title" ${rk_args[@]+"${rk_args[@]}"} \
    --build-arg HTTPS_PROXY="$PROXY" --build-arg HTTP_PROXY="$PROXY" --build-context harborlib="$HERE/../lib" \
    -t "$title:$v" "$HERE"
  echo "已构建 $title:$v(基于 $base)"
}

build_og_one() {  # build_og_one <5.0.3|7.0.0>
  local tag=$1 base
  case "$tag" in
    5.0.3) base=${OG_503_BASE:-enmotech/opengauss-lite:5.0.3} ;;
    7.0.0) base=${OG_700_BASE:-opengauss/opengauss-server:latest} ;;
    *) echo "不支持的 openGauss 测试库版本 $tag(仅支持 5.0.3 / 7.0.0)" >&2; exit 2 ;;
  esac
  need_image "$base"
  docker build --build-arg OG_IMAGE="$base" -t "gsdb-eval-og:$tag" "$HERE/db"
  echo "已构建 gsdb-eval-og:$tag(基于 $base)"
}

build_og() {
  local want=${1:-all}
  case "$want" in
    5.0.3|7.0.0) build_og_one "$want" ;;
    all)
      build_og_one 5.0.3
      if docker image inspect "${OG_700_BASE:-opengauss/opengauss-server:latest}" >/dev/null 2>&1; then
        build_og_one 7.0.0
      else
        echo "跳过 gsdb-eval-og:7.0.0:本机没有 ${OG_700_BASE:-opengauss/opengauss-server:latest}" >&2
      fi ;;
    *) echo "用法:env/build.sh og [5.0.3 | 7.0.0 | all]" >&2; exit 2 ;;
  esac
}

# 白名单:从每个版本的产品 runtime 镜像里取 registry(对应「现场按该版本导入了白名单」),作为构建上下文 wlsrc 传进去
build_grmp() {
  local tmp v img cid
  local have=""
  tmp=$(mktemp -d)
  for v in $ALL_VERSIONS; do
    img=$(base_of runtime "$v")
    # 本机已清掉的老版本跳过(白名单里就没有它);最后一个版本必须在
    if ! docker image inspect "$img" >/dev/null 2>&1; then echo "跳过 $v:本机没有 $img" >&2; continue; fi
    cid=$(docker create "$img")
    docker cp "$cid:/opt/agent/config/opencode/skills/scripts/registry" "$tmp/$v" >/dev/null
    docker rm "$cid" >/dev/null
    have="$have $v"
  done
  local current=${ALL_VERSIONS##* }
  img=$(base_of runtime "$current"); need_image "$img"
  # mock 自己跑在最后一个版本的产品镜像的 Python 上(psycopg2 / PyYAML / cryptography 都在)
  docker build --build-context agent="$REPO/agent" --build-context wlsrc="$tmp" \
    --build-arg MOCK_BASE="$img" --build-arg WL_VERSIONS="${have# }" -t gsdb-eval-grmp:latest -t "gsdb-eval-grmp:$current" "$HERE/grmp"
  rm -rf "$tmp"
  echo "已构建 gsdb-eval-grmp:latest(mock 代码取自 $REPO/agent;白名单${have})"
}

# ---------------------------------------------------------------- 评测用叠加镜像与回放 grmp 镜像(只用于 Harbor 评测)
WS_BASE=${WS_BASE:-v1.6.0}        # 基础版本:gsdb-eval-runtime:$WS_BASE 与产品镜像 gaussdb-agent-runtime:agent-$WS_BASE-…
WS_SINCE=${WS_SINCE:-4450252}     # 产品镜像对应的提交(v1.6.0),与工作区互相核对用
WS_TAG=${WS_TAG:-v1.6.1-ws}       # 叠加镜像 gsdb-eval-runtime:$WS_TAG;也是回放 grmp 镜像里工作区那份白名单的名字(= EVAL_WL)
GRMP_REPLAY_TAG=${GRMP_REPLAY_TAG:-gsdb-eval-grmp:replay-v1.6.1}

refuse_existing() {
  if docker image inspect "$1" >/dev/null 2>&1; then
    echo "已有镜像 $1,不覆盖(换标签:WS_TAG / GRMP_REPLAY_TAG)" >&2; exit 1
  fi
}

# 交付目录(要装进镜像的技能、common、registry、AGENTS.md、插件)里缺 o+r 的文件 / 缺 o+x 的目录:列出来告警,不拦构建 ——
# 叠加镜像由 overlay_ws.py 统一成 0644 / 0755,镜像里读得到;按原样权限打包的发布镜像会读不到(强制检查在发版清单里)。
check_readable() {
  local bad
  bad=$(cd "$REPO" && { find agent/skills agent/common agent/scripts/registry docker/opencode-plugins \
          \( -name __pycache__ -prune \) -o \( -type f ! -perm -o+r -print \) -o \( -type d ! -perm -o+x -print \);
        find agent/AGENTS.md agent/install-opencode.sh ! -perm -o+r -print; } 2>/dev/null)
  if [ -n "$bad" ]; then
    echo "告警:交付目录里有其他用户读不到的文件或进不去的目录(叠加镜像里已统一成 0644/0755,工作区请补 o+r / o+x):" >&2
    echo "$bad" | sed 's/^/  /' >&2
  fi
}

build_runtime_ws() {
  local base="gsdb-eval-runtime:$WS_BASE" tag="gsdb-eval-runtime:$WS_TAG" product tmp cid
  product=$(base_of runtime "$WS_BASE")
  need_image "$base"; refuse_existing "$tag"
  check_readable
  tmp=$(mktemp -d)
  mkdir -p "$tmp/base/opt/agent/config" "$tmp/ws"
  # 比对对象就是要叠上去的那个镜像(它的 /opt/agent 与产品镜像相同);docker create 只建不启动
  cid=$(docker create "$base")
  docker cp "$cid:/opt/agent/config/opencode" "$tmp/base/opt/agent/config/opencode" >/dev/null
  docker cp "$cid:/opt/agent/opencode-plugins" "$tmp/base/opt/agent/opencode-plugins" >/dev/null
  docker rm "$cid" >/dev/null
  # 工作区的安装产物:与产品镜像同一个安装脚本、同样的 --path-as(docker/Dockerfile)
  if ! (cd "$REPO/agent" && bash install-opencode.sh --dest "$tmp/ws/skills" --no-backup \
        --path-as /data/config/opencode/skills --agents-md "$tmp/ws/AGENTS.md" >"$tmp/install.log" 2>&1); then
    cat "$tmp/install.log" >&2; rm -rf "$tmp"; exit 1
  fi
  cp -R "$REPO/docker/opencode-plugins" "$tmp/ws/opencode-plugins"
  python3 "$HERE/overlay_ws.py" --base "$tmp/base" --ws "$tmp/ws" --out "$tmp/ctx" --repo "$REPO" --since "$WS_SINCE" \
    --product-image "$product" --base-image "$base" --tag "$tag" || { rm -rf "$tmp"; exit 1; }
  docker build -f "$HERE/Dockerfile.ws161" --build-arg BASE_IMAGE="$base" --build-arg OVERLAY_TAG="$tag" -t "$tag" "$tmp/ctx"
  rm -rf "$tmp"
  echo "已构建 $tag(基于 $base;叠了哪些文件见镜像里的 /opt/eval/OVERLAY.txt)"
}

build_grmp_replay() {
  local product tmp cid
  product=$(base_of runtime "$WS_BASE")
  need_image "$product"; refuse_existing "$GRMP_REPLAY_TAG"
  tmp=$(mktemp -d)
  cp -R "$REPO/agent/scripts/registry" "$tmp/$WS_TAG"     # 工作区白名单:与叠加镜像里的技能同一份
  cid=$(docker create "$product")
  docker cp "$cid:/opt/agent/config/opencode/skills/scripts/registry" "$tmp/$WS_BASE" >/dev/null
  docker rm "$cid" >/dev/null
  docker build --build-context agent="$REPO/agent" --build-context wlsrc="$tmp" \
    --build-arg MOCK_BASE="$product" --build-arg WL_VERSIONS="$WS_TAG $WS_BASE" -t "$GRMP_REPLAY_TAG" "$HERE/grmp"
  rm -rf "$tmp"
  echo "已构建 $GRMP_REPLAY_TAG(mock 代码取自 $REPO/agent;白名单 $WS_TAG = 工作区、$WS_BASE = 产品镜像;:latest 没动)"
}

build_grmp_replay_dml() {  # 回放 grmp 镜像,白名单按交付 DML 导入(与现场中间件同一套脚本),名字 $WL_NAME
  local src=${SRC:-$REPO} wl=${WL_NAME:-v1.6.1} product tmp
  product=$(base_of runtime "${DML_PY_VERSION:-v1.6.1}")      # mock 跑在这个产品镜像的 Python 上
  need_image "$product"; refuse_existing "$GRMP_REPLAY_TAG"
  [ -f "$src/docs/delivery/scripts.sql" ] || { echo "没有交付白名单 $src/docs/delivery/scripts.sql" >&2; exit 1; }
  if [ "${WL_API:-1}" = 1 ] && [ ! -f "$src/docs/delivery/scripts-api.sql" ]; then
    echo "没有管控 API 登记 $src/docs/delivery/scripts-api.sql(1.7.0 以前的检出设 WL_API=0)" >&2; exit 1
  fi
  tmp=$(mktemp -d); mkdir -p "$tmp/$wl"
  cp "$src/docs/delivery/scripts.sql" "$tmp/$wl/scripts.sql"
  [ "${WL_API:-1}" != 1 ] || cp "$src/docs/delivery/scripts-api.sql" "$tmp/$wl/scripts-api.sql"
  cp -R "$src/agent/scripts/registry" "$tmp/$wl/registry"           # 只取只读标记
  cp "$HERE/grmp-replay-image/wl_import.py" "$tmp/wl_import.py"
  docker build --build-context agent="$src/agent" --build-context wlsrc="$tmp" \
    --build-arg MOCK_BASE="$product" --build-arg WL_VERSIONS="$wl" -t "$GRMP_REPLAY_TAG" "$HERE/grmp"
  rm -rf "$tmp"
  echo "已构建 $GRMP_REPLAY_TAG(mock 代码取自 $src/agent;白名单 $wl = $src/docs/delivery/scripts.sql$(
    [ "${WL_API:-1}" != 1 ] || echo " + scripts-api.sql");运行时 $product)"
}

case "${1:-all}" in
  runtime-ws) build_runtime_ws ;;
  grmp-replay) build_grmp_replay ;;
  grmp-replay-dml) build_grmp_replay_dml ;;
  runtime) if [ -n "${2:-}" ]; then build_eval runtime "$2"; else for v in $ALL_VERSIONS; do build_eval runtime "$v"; done; fi ;;
  kbimport) if [ -n "${2:-}" ]; then build_eval kbimport "$2"; else for v in $KB_VERSIONS; do build_eval kbimport "$v"; done; fi ;;
  inspect) build_eval inspect "${2:?用法:env/build.sh inspect <版本>(如 v1.7.0)}" ;;
  og) build_og "${2:-all}" ;;
  grmp) build_grmp ;;
  all) for v in $ALL_VERSIONS; do build_eval runtime "$v"; done
       for v in $KB_VERSIONS; do build_eval kbimport "$v"; done
       build_og all; build_grmp ;;
  *) echo "用法:env/build.sh [all | runtime [版本] | kbimport [版本] | inspect <版本> | og [5.0.3|7.0.0|all] | grmp | runtime-ws | grmp-replay | grmp-replay-dml]" >&2; exit 2 ;;
esac
