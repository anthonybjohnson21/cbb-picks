"""Daily job: update data, make picks, grade old picks, write the website data.
Normal use (GitHub does this for you):  python engine/run_daily.py
Test use: --no-fetch --now 2026-12-01T17:00:00Z --mask-future  (replays a past day from saved data)"""
import argparse, json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument('--no-fetch', action='store_true'); ap.add_argument('--now'); ap.add_argument('--mask-future', action='store_true')
ap.add_argument('--root', default=str(Path(__file__).resolve().parent.parent))
a = ap.parse_args()
root = Path(a.root); (root / 'data').mkdir(exist_ok=True); (root / 'docs').mkdir(exist_ok=True)
now = datetime.fromisoformat(a.now.replace('Z', '+00:00')) if a.now else datetime.now(timezone.utc)

def load(p, default):
    return json.load(open(p)) if Path(p).exists() else default
state = dict(games=load(root / 'data/games.json', []), lines=load(root / 'data/lines.json', {}), stats=load(root / 'data/stats.json', {}))

if not a.no_fetch:
    key = os.environ.get('CBBD_API_KEY', '').strip()
    if key.lower().startswith('bearer '): key = key[7:].strip()
    if not key:
        sys.exit('No API key found. In GitHub: Settings > Secrets and variables > Actions > New repository secret named CBBD_API_KEY.')
    print('Fetching...'); state = core.fetch_update(state, key, now)
    json.dump(state['games'], open(root / 'data/games.json', 'w'), separators=(',', ':'))
    json.dump(state['lines'], open(root / 'data/lines.json', 'w'), separators=(',', ':'))
    json.dump(state['stats'], open(root / 'data/stats.json', 'w'), separators=(',', ':'))

if a.mask_future:       # test only: pretend games after "now" have not been played yet
    for g in state['games']:
        if datetime.fromisoformat(g['startDate'].replace('Z', '+00:00')) > now:
            g['status'] = 'scheduled'; g['homePoints'] = None; g['awayPoints'] = None
    st = state['stats']
    if isinstance(st, list):  # old snapshot list -> newest not after now
        ok = [s for s in st if s['asOf'] <= str(now.date())]; state['stats'] = dict(asOf=ok[-1]['asOf'], rows=core.compact_stats(ok[-1]['rows']))

G = core.build_G(state, now)
picks, checked = core.make_picks(G)
log = core.update_log(load(root / 'docs/log.json', []), picks, G, now)
rec = core.record(log)
graded = [e for e in log if e['result'] in ('W', 'L', 'P')]
graded.sort(key=lambda e: e['tip'], reverse=True)
data = dict(updated=now.isoformat(), statsAsOf=state['stats'].get('asOf'), checked=checked, picks=picks, record=rec, recent=graded[:80],
            rules=[dict(core.rule_card(r), kind=r['kind']) for r in core.RULES])
json.dump(data, open(root / 'docs/data.json', 'w'), separators=(',', ':'))
json.dump(log, open(root / 'docs/log.json', 'w'), separators=(',', ':'))
print(f"{now:%Y-%m-%d %H:%M} UTC | games checked {checked} | picks {len(picks)} (ats {sum(p['kind']=='ats' for p in picks)}, ou {sum(p['kind']=='ou' for p in picks)}) | record {rec['all']} | pending {rec['pending']}")
