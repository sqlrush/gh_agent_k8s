# 非交互 bash 启动前锁定关键目录与配置路径变量，保持运行时路径固定
readonly GSDB_SKILLS_DIR GSDB_ROOTSPEC_HOME OPENCODE_CONFIG BASH_ENV 2>/dev/null || true
