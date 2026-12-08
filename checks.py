"""Daily self-check. Critical problems stop anything from being saved; warnings are reported but do not stop the job."""
from collections import Counter
from datetime import datetime, timedelta
import numpy as np, pandas as pd


def in_season(now):
    return now.month in (11, 12, 1, 2, 3) or (now.month == 4 and now.day < 8)


def bad_lines(G):
    L = G[G.upcoming]
    if not len(L): return set()
    m = ((L.spread.abs() > 60) | (L.total < 100) | (L.total > 220) | (L.spread.notna() & L.total.notna() & (L.total < 2 * L.spread.abs())))
    return set(L[m].id)


def run(state, G, picks, log, now, rec):
    crit, warn = [], []
    games = {g['id']: g for g in state['games']}
    season_games = G
    # 1. is there any data at all, and any games near today?
    if in_season(now):
        if not state['games']:
            crit.append("No games were downloaded at all.")
        else:
            near = [g for g in state['games'] if g.get('startDate') and abs((datetime.fromisoformat(g['startDate'].replace('Z', '+00:00')) - now).days) <= 3]
            if not near: warn.append("No games found within 3 days of today. This can be normal on a rare off day.")
    # 2. betting lines that look wrong
    L = G[G.upcoming]
    bad_ids = set()
    if len(L):
        bad_ids = bad_lines(G)
        if bad_ids:
            frac = len(bad_ids) / len(L)
            (crit if frac > 0.05 else warn).append(f"{len(bad_ids)} of {len(L)} upcoming games have a betting line that looks wrong (spread over 60, or total outside 100-220). Those games were dropped from the picks.")
    picks = [p for p in picks if p['id'] not in bad_ids]
    # 3. final scores that look wrong
    F = G[(G.status == 'final') & G.spread.notna()]      # games with lines only (non-Division I games have none)
    if len(F):
        badf = F[(F.homePoints < 20) | (F.awayPoints < 20) | (F.homePoints > 200) | (F.awayPoints > 200)]
        if len(badf): (crit if len(badf) / len(F) > 0.02 else warn).append(f"{len(badf)} final scores look impossible (under 20 or over 200 points) in games that had betting lines.")
    # 4. picks that do not make sense
    for p in picks:
        if p['kind'] == 'ats' and not (p['matchup'].startswith(p['team'] + ' at ') or (' at ' + p['team']) in p['matchup']):
            crit.append(f"Pick '{p['pick']}' names a team that is not in '{p['matchup']}'.")
        if p['kind'] == 'ats' and p['id'] in games and p['team'] not in (games[p['id']]['homeTeam'], games[p['id']]['awayTeam']):
            crit.append(f"Pick '{p['pick']}' does not match game {p['id']}.")
    # 5. duplicates
    dup = [k for k, v in Counter((p['id'], p['kind']) for p in picks).items() if v > 1]
    if dup: crit.append(f"{len(dup)} duplicate picks were made for the same game.")
    dl = [k for k, v in Counter((e['id'], e['kind']) for e in log).items() if v > 1]
    if dl: crit.append(f"{len(dl)} picks are saved twice in the record.")
    # 6. regrade a sample of finished picks a second, independent way (from the raw saved games)
    graded = [e for e in log if e['result'] in ('W', 'L', 'P')][-60:]
    for e in graded:
        g = games.get(e['id'])
        if not g or g.get('status') != 'final' or g.get('homePoints') is None:
            crit.append(f"Graded pick '{e['pick']}' ({e['matchup']}) has no final score on file."); continue
        hp, ap = g['homePoints'], g['awayPoints']
        v = ((hp - ap if e['team'] == g['homeTeam'] else ap - hp) + e['line']) if e['kind'] == 'ats' else (e['line'] - (hp + ap))
        want = 'W' if v > 0 else ('L' if v < 0 else 'P')
        if want != e['result']: crit.append(f"Grading mismatch: '{e['pick']}' ({e['matchup']}) is saved as {e['result']} but the final score says {want}.")
    # 7. picks stuck waiting for a score
    stuck = [e for e in log if e['result'] is None and (now - datetime.fromisoformat(e['tip'])).days >= 4]
    if stuck: warn.append(f"{len(stuck)} picks have been waiting more than 4 days for a final score: " + "; ".join(e['matchup'] for e in stuck[:3]))
    # 8. record arithmetic
    n_all = rec['all']['w'] + rec['all']['l'] + rec['all']['p']
    if n_all + rec['pending'] + sum(e['result'] == 'V' for e in log) != len(log): crit.append("The record totals do not add up to the number of saved picks.")
    # 9. suspiciously many picks
    if len(L) >= 20 and len(picks) > 0.5 * len(L): warn.append(f"{len(picks)} picks out of {len(L)} games is unusually high. Something may be matching too easily.")
    # 10. stale team stats
    asof = state['stats'].get('asOf')
    if in_season(now) and asof and (now.date() - datetime.fromisoformat(asof).date()).days > 10: warn.append(f"Team stats are old (as of {asof}).")
    return crit, warn, picks
