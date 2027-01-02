"""Daily job: update data, make picks, grade old picks, write the website data.
Normal use (GitHub does this for you):  python engine/run_daily.py
Test use: --no-fetch --now 2026-12-01T17:00:00Z --mask-future  (replays a past day from saved data)"""
import argparse, json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core, trends, checks
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument('--monthly', action='store_true'); ap.add_argument('--no-fetch', action='store_true'); ap.add_argument('--now'); ap.add_argument('--mask-future', action='store_true')
ap.add_argument('--root', default=str(Path(__file__).resolve().parent))
a = ap.parse_args()
root = Path(a.root)
now = datetime.fromisoformat(a.now.replace('Z', '+00:00')) if a.now else datetime.now(timezone.utc)

def load(p, default):
    return json.load(open(p)) if Path(p).exists() else default
state = dict(games=load(root / 'games.json', []), lines=load(root / 'lines.json', {}), stats=load(root / 'stats.json', {}))

def stop(title, lines):
    open(root / 'notify.md', 'w').write(f"# {title}\n\n" + "\n".join(f"- {x}" for x in lines) + "\n\nNothing was saved from this run, so your record and picks are unchanged. The next scheduled run will try again.\n")
    print(title); [print(' -', x) for x in lines]; sys.exit(0)

if not a.no_fetch:
    key = os.environ.get('CBBD_API_KEY', '').strip()
    if key.lower().startswith('bearer '): key = key[7:].strip()
    if not key:
        sys.exit('No API key found. In GitHub: Settings > Secrets and variables > Actions > New repository secret named CBBD_API_KEY.')
    print('Fetching...')
    try:
        state = core.fetch_update(state, key, now)
    except Exception as ex:
        code = getattr(ex, 'code', None)
        hint = {401: 'The key was rejected (401). Check that the CBBD_API_KEY secret is correct and still valid.',
                403: 'Access was refused (403). The key may be blocked or not allowed for this data.',
                429: 'Too many requests (429). The monthly or daily request limit has probably been used up. Wait for it to reset or cut the number of runs.'}.get(code)
        if hint is None and code and code >= 500: hint = f'The data service had a problem on its end ({code}). It usually clears up on its own.'
        stop('Data check FAILED: could not download data', [f"The data service did not respond correctly ({type(ex).__name__}, status {code if code else 'none'}, {str(ex)[:120]}).", hint or "If this keeps happening, check that your API key is still valid and that you have not used up your request limit."])

if a.mask_future:       # test only: pretend games after "now" have not been played yet
    for g in state['games']:
        if datetime.fromisoformat(g['startDate'].replace('Z', '+00:00')) > now:
            g['status'] = 'scheduled'; g['homePoints'] = None; g['awayPoints'] = None
    st = state['stats']
    if isinstance(st, list):  # old snapshot list -> newest not after now
        ok = [s for s in st if s['asOf'] <= str(now.date())]; state['stats'] = dict(asOf=ok[-1]['asOf'], rows=core.compact_stats(ok[-1]['rows']))

G = core.build_G(state, now)
rstate = load(root / 'rules_state.json', dict(paused={}, changes=[], lastReview=None))
picks, checked = core.make_picks(G, set(rstate.get('paused', {})))
bad = checks.bad_lines(G); picks = [p for p in picks if p['id'] not in bad]      # never log a pick on a broken line
log = core.update_log(load(root / 'log.json', []), picks, G, now)
crit, warn, picks = checks.run(state, G, picks, log, now, core.record(log))
if crit:
    stop('Data check FAILED: nothing was saved', crit + [f'(warning) {w}' for w in warn])
notes_monthly = None
monthly = a.monthly or os.environ.get('MONTHLY', '').lower() == 'true' or os.environ.get('EVENT_SCHEDULE', '') == '45 11 1 * *'
if monthly:
    rstate, report, events = core.monthly_review(log, rstate, now)
    notes_monthly = report + '\n'
    print('Monthly review done:', len(events), 'changes')
rec = core.record(log)
cur = G[(~G.upcoming) & (G.status == 'final')]; up = G[G.upcoming].copy()
try:
    trend_list = trends.build(cur, up)
except Exception as ex:                      # trends are a bonus: never let them stop the picks
    print('trends skipped:', ex); trend_list = []
# keep yesterday's picks and trends visible for about 24 hours (with results)
from datetime import timedelta
cut = (now - timedelta(hours=36)).isoformat()
curkeys = {(p['id'], p['kind']) for p in picks}
yest = [e for e in log if e['tip'] > cut and (e['id'], e['kind']) not in curkeys and e['result'] != 'V']
yest.sort(key=lambda e: e['tip'], reverse=True)
tlog = load(root / 'trends_log.json', []); have = {(t['id'], t['text']) for t in tlog}
for t in trend_list:
    if (t['id'], t['text']) not in have: tlog.append(dict(t, seen=now.isoformat()))
tlog = core.grade_trends(tlog, G)
try:
    core.annotate_trends(trend_list, tlog, G)      # live record under each trend; a bonus, never stops the run
except Exception as ex:
    print('trend records skipped:', ex)
try:
    clog = load(root / 'cheat_log.json', [])
    cheat, clog = core.cheat_sheet(log, tlog, G, picks, trend_list, clog)     # the Cheat Sheet tab; a bonus, never stops the run
    json.dump(clog, open(root / 'cheat_log.json', 'w'), separators=(',', ':'))
except Exception as ex:
    print('cheat sheet skipped:', ex); cheat = None
tkeys = {(t['id'], t['text']) for t in trend_list}
trends_recent = [t for t in tlog if t['tip'] > cut and (t['id'], t['text']) not in tkeys]
teamconf = {}
for _, g in G.iterrows():
    for tm, cf in ((g.homeTeam, g.homeConference), (g.awayTeam, g.awayConference)):
        if isinstance(cf, str) and tm not in teamconf: teamconf[tm] = cf
graded = [e for e in log if e['result'] in ('W', 'L', 'P')]
graded.sort(key=lambda e: e['tip'], reverse=True)
health = dict(ok=not warn, checkedAt=now.isoformat(), warnings=warn)
data = dict(health=health, updated=now.isoformat(), statsAsOf=state['stats'].get('asOf'), checked=checked, picks=picks, record=rec, recent=graded[:80],
            ruleState=dict(paused=rstate.get('paused', {}), changes=rstate.get('changes', [])[-10:], lastReview=rstate.get('lastReview')), trends=trend_list, cheat=cheat, trendRecord=core.trend_record(tlog), teamConf=teamconf, trendsRecent=trends_recent, yesterday=yest, rules=[dict(core.rule_card(r), kind=r['kind']) for r in core.RULES])
# everything passed the checks: now save
if not a.no_fetch:
    for name, obj in (('games', state['games']), ('lines', state['lines']), ('stats', state['stats'])):
        json.dump(obj, open(root / f'{name}.json', 'w'), separators=(',', ':'))
    if state['stats'].get('rows'):            # keep every Sunday's team stats so rules can be re-tested later
        sh = load(root / 'stats_history.json', [])
        if state['stats']['asOf'] not in {x['asOf'] for x in sh}:
            sh.append(state['stats']); json.dump(sh, open(root / 'stats_history.json', 'w'), separators=(',', ':'))
json.dump(tlog, open(root / 'trends_log.json', 'w'), separators=(',', ':'))
if monthly: json.dump(rstate, open(root / 'rules_state.json', 'w'), indent=1)
notes = [x for x in [notes_monthly, ("## Data check warnings\n\n" + "\n".join('- ' + w for w in warn) + "\n") if (warn and notes_monthly) else None] if x]   # warnings only email with the monthly review; failures email at once
if notes: open(root / 'notify.md', 'w').write("\n".join(notes))
json.dump(data, open(root / 'data.json', 'w'), separators=(',', ':'))
json.dump(log, open(root / 'log.json', 'w'), separators=(',', ':'))
print(f"{now:%Y-%m-%d %H:%M} UTC | games checked {checked} | picks {len(picks)} (ats {sum(p['kind']=='ats' for p in picks)}, ou {sum(p['kind']=='ou' for p in picks)}) | record {rec['all']} | pending {rec['pending']}")
