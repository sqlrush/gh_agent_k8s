"""环境档案本地缓存存储(<state_dir>/env_profiles/<instance_key>.json, 0600 原子写入)。"""
from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Optional

from .. import session
from ..config import Connection, state_dir
from .schema import SCHEMA_VERSION, EnvFingerprint, EnvProfile

_DIRNAME = "env_profiles"
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _writable() -> bool:
    """仅当状态目录已显式配置或默认目录存在时落盘,不在开发机无配置目录下乱写文件。"""
    return bool(os.environ.get("GSDB_HOME") or os.environ.get("GDAA_HOME") or state_dir().is_dir())


def _slug(raw: str) -> str:
    cleaned = _SAFE_RE.sub("-", str(raw or "").strip()).strip("-.")
    return cleaned or "default"


def instance_key_for(conn: Connection) -> str:
    """按「目标实例 + 目标诊断库」生成稳定安全键名,避免同实例不同业务库档案互覆盖。"""
    target = session.target_of(conn)
    db = conn.route_db or conn.database or "postgres"
    return "%s__%s" % (_slug(target), _slug(db))


def profile_path(instance_key: str) -> pathlib.Path:
    return state_dir() / _DIRNAME / ("%s.json" % _slug(instance_key))


def load_profile(instance_key: str) -> Optional[EnvProfile]:
    """读取缓存档案;不存在、损坏或 schema 版本不兼容时返回 None。"""
    path = profile_path(instance_key)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if str(raw.get("schema_version") or "") != SCHEMA_VERSION:
        return None
    try:
        return EnvProfile.from_dict(raw)
    except (TypeError, ValueError):
        return None


def save_profile(profile: EnvProfile) -> Optional[pathlib.Path]:
    """以 0600 权限原子落盘;不可写或盘满时静默返回 None,不阻断主流程。"""
    if not _writable() or not profile.instance_key:
        return None
    path = profile_path(profile.instance_key)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        tmp.write_text(json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        return path
    except OSError:
        return None


def delete_profile(instance_key: str) -> bool:
    path = profile_path(instance_key)
    try:
        path.unlink()
        return True
    except OSError:
        return False


def fingerprint_matches(cached: Optional[EnvProfile], live: Optional[EnvFingerprint]) -> bool:
    """核对缓存档案与实时指纹是否一致:版本、启动时间、主备、非默认参数计数/MD5、统计重置全一致才复用。"""
    if cached is None or live is None:
        return False
    if cached.schema_version != SCHEMA_VERSION:
        return False
    if not live.version_raw or not live.guc_md5:
        return False
    old = cached.fingerprint
    return (
        old.version_raw == live.version_raw
        and old.start_time == live.start_time
        and old.in_recovery == live.in_recovery
        and old.nondefault_guc_cnt == live.nondefault_guc_cnt
        and old.guc_md5 == live.guc_md5
        and old.stats_reset == live.stats_reset
    )
