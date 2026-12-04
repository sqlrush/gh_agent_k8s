"""把本次计划与索引目录核对结果记入同一实例的诊断台账。"""
import datetime

from common.env_profile.store import instance_key_for
from common.evidence.ledger import EvidenceItem, append_items, load_ledger, update_ledger


def record_plan(path, connection, ev):
    ledger = load_ledger(path)
    if ledger.instance_key != instance_key_for(connection):
        raise ValueError("所选会话与诊断台账属于不同实例")
    tables = tuple(f"{t.schema}.{t.name}" for t in ev.tables)
    if not tables or not ev.plan.strip():
        raise ValueError("没有本次查询的表目录和执行计划，无法追加证据")
    plans = ev.plan.strip()
    indexes = [i.definition for i in ev.indexes]
    ts = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
    statement = "实际执行计划" if ev.analyzed else "估算执行计划"
    summary = f"本次语句 {ev.sql}。{statement}：{plans}。已核对索引目录：" + ("；".join(indexes) or "未查到索引")
    for t in ev.tables:
        summary += f"。{t.schema}.{t.name} 当前 {t.cur_pages} 页，目录估算 {t.tuples} 行"
    item = EvidenceItem(id="", source="sqltune.plan", category="sql", summary=summary,
                        metric="observed_plan", objects=tables, ts=ts)
    updated, _ = update_ledger(path, ledger, lambda current: append_items(current, (item,)))
    return updated.items[-1].id
