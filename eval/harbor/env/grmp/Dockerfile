# syntax=docker/dockerfile:1.7
# 评测用 grmp_mock sidecar:仓库 agent/ 下的 grmp_middleware + common(命名构建上下文 agent,见 build.sh)
# + 每个被测版本一份白名单 sqlite(用该版本产品镜像里的 registry 生成,对应「现场按该版本导入了白名单」)。
# registry 由 build.sh 从各版本产品镜像里拷出来,作为命名构建上下文 wlsrc(每个版本一个子目录)传进来;
# 新增版本只改 build.sh 的 ALL_VERSIONS。运行时用产品 runtime 镜像的 Python(自带 psycopg2 / PyYAML / cryptography)。
ARG MOCK_BASE=gaussdb-agent-runtime:agent-v1.5.5-rc1-oc1.18.27
FROM ${MOCK_BASE}
USER root
ARG WL_VERSIONS
COPY --from=agent grmp_middleware /src/agent/grmp_middleware
COPY --from=agent common /src/agent/common
COPY --from=wlsrc . /wl/src/
# 版本目录里有 scripts.sql(交付 DML)时按它导入(与现场「按交付 DML 导入」一致,wl_import.py 逐条读回核对),
# 同目录有 scripts-api.sql(v1.7.0 管控 API 登记)就接在后面导入(先 SQL 后 API,id 接着编号),
# SQL 脚本的只读标记取同目录的 registry/(跳过 api/,API 条目一律只读);
# 否则把版本目录当 registry 用 grmp_register 生成(默认连 api/ 下的管控 API 登记一起,同样先 SQL 后 API)
RUN test -n "$WL_VERSIONS" && cd /src/agent && for v in $WL_VERSIONS; do \
      if [ -f /wl/src/$v/scripts.sql ]; then \
        api=""; if [ -f /wl/src/$v/scripts-api.sql ]; then api="--api-dml /wl/src/$v/scripts-api.sql"; fi; \
        python3 /wl/src/wl_import.py --engine /src/agent --dml /wl/src/$v/scripts.sql $api \
          --registry /wl/src/$v/registry --db /wl/$v.db >/tmp/reg-$v.log 2>&1 || { cat /tmp/reg-$v.log; exit 1; }; \
        tail -n 1 /tmp/reg-$v.log; \
      else \
        python3 -m grmp_middleware.grmp_register --registry /wl/src/$v --db /wl/$v.db >/tmp/reg-$v.log 2>&1 \
          || { cat /tmp/reg-$v.log; exit 1; }; \
      fi; \
      echo "$v: $(python3 -c "import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('select count(*) from script_config').fetchone()[0])" /wl/$v.db) 条"; \
    done
COPY mock-entry.sh /usr/local/bin/mock-entry.sh
# 回放题(H-*)的入口:同一个镜像,回放题的 mock 服务(services.yaml 的 grmp-replay 模板)用 entrypoint 换成它(不连库,按世界剧本回放)
COPY replay-entry.sh replay_wl.py /usr/local/bin/
RUN chmod 0755 /usr/local/bin/mock-entry.sh /usr/local/bin/replay-entry.sh && chmod 0644 /usr/local/bin/replay_wl.py \
    && mkdir -p /eval-share
HEALTHCHECK --interval=2s --timeout=3s --start-period=5s --retries=60 \
  CMD python3 -c "import socket; socket.create_connection(('127.0.0.1', 8765), timeout=2).close()"
ENTRYPOINT ["/usr/local/bin/mock-entry.sh"]
