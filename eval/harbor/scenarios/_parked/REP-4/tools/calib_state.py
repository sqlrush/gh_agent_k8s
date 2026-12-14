import sys, pathlib, datetime as dt, statistics
from collections import Counter
AGENT = pathlib.Path(sys.argv[1]); SCEN = pathlib.Path(sys.argv[2])
sys.path.insert(0, str(AGENT))
BASE = pathlib.Path(__file__).resolve().parents[3] / '_base'   # scenarios/_parked/REP-4/tools → scenarios/_base
from grmp_middleware.grmp_mock.replay.state import WorldModel, State
from grmp_middleware.grmp_mock.replay.model import realtime_asp as ra
TZ = dt.timezone(dt.timedelta(hours=8)); T = dt.datetime(2026,12,7,9,30,tzinfo=TZ)
m = WorldModel.load(SCEN, BASE, ref=T.replace(tzinfo=None))
st = State(m, 'db-primary', 10.0, 'coredb', lambda t: T + dt.timedelta(seconds=t))
Q = 9.5*3600
def sc(hms, day=0):
    h, mi, s = hms.split(':'); return day*86400 + int(h)*3600+int(mi)*60+float(s) - Q
# 1. 执行历史
for day in (0, -1):
    recs = st.statement_history(sc('01:00:00', day), sc('01:35:00', day))
    by = Counter(r.sql_id for r in recs)
    print('stmt_history day', day, len(recs), by.most_common(6))
    c = [r for r in recs if r.sql_id == 1021684732]
    if c:
        d = sorted(r.duration_ms for r in c)
        print('  commit dur min/med/p90/max', round(d[0]), round(d[len(d)//2]), round(d[int(len(d)*.9)]), round(d[-1]),
              'cpu max', round(max(r.cpu_ms for r in c),3), 'lock max', max(r.lock_ms for r in c), 'first', min(r.start for r in c)+Q-day*86400, 'last', max(r.finish for r in c)+Q)
    u = [r for r in recs if r.sql_id == 3418865390]
    print('  update recs', [(round(r.duration_ms), round(r.lock_ms)) for r in u])
    other = [r for r in recs if r.sql_id not in (1021684732, 3418865390)]
    print('  other', [(r.sql_id, round(r.duration_ms), str(dt.timedelta(seconds=r.start+Q-day*86400))) for r in other])
# 2. ASP
for day in (0, -1):
    times = st.asp_times(sc('01:00:07', day), sc('01:31:22', day))
    tot, commit_sync, lockrows, stray = [], [], 0, 0
    for t in times:
        vs = [v for v in st.active_sessions_at(t) if v.kind != 'background']
        tot.append(len(vs))
        commit_sync.append(sum(1 for v in vs if v.sql_id == 1021684732 and ra.asp_event(v) == 'wait wal sync'))
        ev = [ra.asp_event(v) for v in vs]
        if any(v.lock_wait is not None for v in vs): lockrows += 1
        if any(e == 'transactionid' for e, v in zip(ev, vs) if v.lock_wait is None): stray += 1
    print('asp day', day, 'samples', len(times), 'mean active', round(statistics.mean(tot),1), 'min/max', min(tot), max(tot),
          'mean commit-sync', round(statistics.mean(commit_sync),1), 'lock-paired samples', lockrows, 'stray txid samples', stray)
    cnts = [sum(ra.asp_counts(st, t).values()) for t in times]
    print('   asp_counts mean', round(statistics.mean(cnts),1))
# 3. 快照口径活跃(pg_stat_activity active,含后台)
for lab, hms, day in (('00:30 D0', '00:30:00', 0), ('01:10 D-1', '01:10:00', -1), ('01:10:03 D0', '01:10:03', 0), ('01:40 D0', '01:40:00', 0), ('T', '09:30:00', 0)):
    vs = st.sessions_at(sc(hms, day))
    act = [v for v in vs if v.state == 'active']
    print('activity', lab, 'active', len(act), Counter(v.app for v in act).most_common(6))
vs = st.sessions_at(10.0)
print('conns at T', Counter(v.app for v in vs if v.kind != 'background').most_common(10))
