# syntax=docker/dockerfile:1.7
# GRMP 回放 mock 交付镜像:回放引擎 + 正式回放题的场景剧本(去注释)与题面 + 交付白名单(诊断脚本 + 管控 API 登记);
# 不带参考答案、门槛与标准解。
# 构建上下文由 build.sh 准备(pack.py 拷引擎、剧本与交付白名单 DML,registry 从产品镜像拷)。用法见 entry.py。
# Python 运行时取自产品镜像:删掉智能体本身(/opt/agent、opencode 等)后压成一层,不带产品镜像的标签与历史。
ARG PY_BASE=gaussdb-agent-runtime:agent-v1.6.1-oc1.18.27

FROM ${PY_BASE} AS runtime
USER root
RUN rm -rf /opt/agent /workspace /data /usr/local/bin/opencode /root/.cache /tmp/* \
    && mkdir -p /var/lib/grmp-replay \
    && chown 1000:1000 /var/lib/grmp-replay

FROM scratch AS base
COPY --from=runtime / /
ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 TZ=Asia/Shanghai PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# 白名单 sqlite:按交付的全量 DML 导入,与现场「按交付 DML 导入 script_config」同一口径 —— 先 scripts.sql(诊断脚本),
# 再 scripts-api.sql(v1.7.0 管控 API 登记,同一张表,id 接着编号;pack.py --no-api 时没有这份,也就没有 API 条目);
# SQL 脚本的只读标记取产品 registry(跳过 api/),API 条目一律只读;导完逐条读回核对类型、正文、参数定义、执行库
# 与 DML 一致,API 条目另核对能还原成登记(wl_import.py)
FROM base AS whitelist
ARG WL_NAME=v1.6.1
COPY opt/engine /opt/grmp-replay/engine
COPY wl/ /tmp/wl/
RUN set -e; api=""; if [ -f /tmp/wl/scripts-api.sql ]; then api="--api-dml /tmp/wl/scripts-api.sql"; fi; \
    python3 -I /tmp/wl/wl_import.py --engine /opt/grmp-replay/engine --dml /tmp/wl/scripts.sql $api \
        --registry /opt/grmp-replay/engine/scripts/registry --db "/tmp/$WL_NAME.db"

FROM base
ARG WL_NAME=v1.6.1
ARG VERSION=dev
LABEL org.opencontainers.image.title="gsdb-grmp-replay" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.description="GRMP replay mock: replays GaussDB diagnostic scenes (primary + 2 standbys) over the production GRMP interface"
COPY opt/ /opt/grmp-replay/
COPY --from=whitelist /tmp/${WL_NAME}.db /opt/grmp-replay/wl/${WL_NAME}.db
RUN chmod -R a+rX,go-w /opt/grmp-replay
USER 1000:1000
WORKDIR /var/lib/grmp-replay
EXPOSE 8080
HEALTHCHECK --interval=2s --timeout=3s --start-period=5s --retries=60 CMD ["python3", "/opt/grmp-replay/entry.py", "health"]
ENTRYPOINT ["python3", "/opt/grmp-replay/entry.py"]
CMD ["help"]
