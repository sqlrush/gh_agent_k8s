python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias orderdb
python3 /data/config/opencode/skills/gaussdb-diagnose/scripts/diagnose.py triage --session {session} --query "上线后更新卡顿 锁阻塞 近期变更"
# FANOUT: python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} ||| python3 /data/config/opencode/skills/gaussdb-changes/scripts/changes.py --session {session} --hours 24
