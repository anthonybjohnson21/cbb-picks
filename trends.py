"""Crazy Trends: real head-to-head and streak facts for upcoming games. These are facts to read, NOT betting rules
(streaks and series history were tested on 15 seasons and did not predict results beyond the betting line)."""
import gzip, json
from math import comb, log2
from pathlib import Path
import numpy as np, pandas as pd

HERE = Path(__file__).resolve().parent


def load_history():
    p = HERE / 'history.json.gz'
    if not p.exists():
        return pd.DataFrame(columns=['t', 'home', 'away', 'hp', 'ap', 'sp', 'tt'])
    H = json.load(gzip.open(p, 'rt')); T = H['teams']
    return pd.DataFrame(dict(t=pd.to_datetime(H['t'], unit='s', utc=True), home=[T[i] for i in H['h']], away=[T[i] for i in H['a']],
                             hp=H['hp'], ap=H['ap'], sp=pd.array(H['sp'], dtype='float64'), tt=pd.array(H['tt'], dtype='float64')))


def tail(n, k):
    """chance of k or more out of n by a fair coin"""
    return sum(comb(n, i) for i in range(k, n + 1)) / 2 ** n


def strength(p):
    return int(max(1, min(10, round(-log2(max(p, 1e-9))))))


def run_length(vals):
    """length of the run of identical, non-zero, known values at the end of a list (newest last)"""
    if not vals or vals[-1] in (0, None) or pd.isna(vals[-1]): return 0, 0
    last = vals[-1]; k = 0
    for v in reversed(vals):
        if v == last: k += 1
        else: break
    return k, last


def build(cur, upcoming):
    """cur: finished games of this season (t, homeTeam, awayTeam, homePoints, awayPoints, spread, total).
       upcoming: games still to play (id, t, homeTeam, awayTeam, conf, neutral)."""
    hist = load_history()
    c = pd.DataFrame(dict(t=cur.t, home=cur.homeTeam, away=cur.awayTeam, hp=cur.homePoints, ap=cur.awayPoints, sp=cur.spread, tt=cur.total))
    A = pd.concat([hist, c]).sort_values('t').reset_index(drop=True)
    A['m'] = A.hp - A.ap; A['tot'] = A.hp + A.ap
    A['cover_h'] = np.sign(A.m + A.sp); A['ov'] = np.sign(A.tot - A.tt)
    # long form, one row per team per game
    L = pd.concat([pd.DataFrame(dict(t=A.t, team=A.home, opp=A.away, su=np.sign(A.m), cov=A.cover_h, ov=A.ov, d=A.t.dt.date)),
                   pd.DataFrame(dict(t=A.t, team=A.away, opp=A.home, su=-np.sign(A.m), cov=-A.cover_h, ov=A.ov, d=A.t.dt.date))]).sort_values('t')
    byteam = {k: g for k, g in L.groupby('team')}
    games_this_season = pd.concat([cur.homeTeam, cur.awayTeam]).value_counts().to_dict()
    out = []
    for g in upcoming.itertuples():
        h, a = g.homeTeam, g.awayTeam; facts = []
        info = dict(id=int(g.id), matchup=f"{a} at {h}" + (' (neutral site)' if g.neutral else ''), date=str(g.t.tz_convert('America/New_York').date()),
                    tip=g.t.isoformat(), conf=g.homeConference or 'Other',
                    sp=None if pd.isna(g.spread) else float(g.spread), tt=None if pd.isna(g.total) else float(g.total), home=h, away=a)
        # ---- head to head, last 8 meetings
        M = L[(L.team == h) & (L.opp == a)].tail(8)
        if len(M) >= 5:
            o = M.ov.dropna(); o = o[o != 0]
            if len(o) >= 5:
                n = len(o); over = int((o > 0).sum()); under = n - over
                for k, word in ((over, 'Over'), (under, 'Under')):
                    if k >= max(5, n - 1) and k / n >= .85:
                        facts.append(dict(cat='h2h', text=f"The total went {word} in {k} of their last {n} meetings (with a posted total).", score=strength(tail(n, k)), kind='ou', ptype='ou', team='', dir=(1 if word == 'Over' else -1)))
            for team, sign in ((h, 1), (a, -1)):
                cv = M['cov'].dropna() * sign; cv = cv[cv != 0]
                if len(cv) >= 5:
                    n = len(cv); k = int((cv > 0).sum())
                    if k >= max(5, n - 1) and k / n >= .85:
                        facts.append(dict(cat='h2h', text=f"{team} covered the spread in {k} of the last {n} meetings.", score=strength(tail(n, k)), kind='ats', ptype='ats', team=team, dir=1))
            su = list((M.su * 1).values); k, last = run_length(su)       # from the home team's side
            if k >= 5:
                w = h if last > 0 else a; facts.append(dict(cat='h2h', text=f"{w} has won the last {k} meetings in a row.", score=strength(0.5 ** k), kind='su', ptype='su', team=w, dir=1))
        # ---- team streaks
        for team in (h, a):
            T = byteam.get(team)
            if T is None: continue
            T = T.tail(25)
            for col, pos, neg, kind in (('cov', 'has covered the spread', 'has failed to cover the spread', 'ats'), ('ov', 'has seen the total go Over', 'has seen the total go Under', 'ou')):
                k, last = run_length(list(T[col].values))
                if k >= 6:
                    facts.append(dict(cat='streak', text=f"{team} {pos if last > 0 else neg} in {k} straight games.", score=strength(0.5 ** k), kind=kind, ptype=kind, team=(team if kind == 'ats' else ''), dir=(1 if last > 0 else -1)))
            k, last = run_length(list(T.su.values))
            if k >= 8:
                facts.append(dict(cat='streak', text=f"{team} has {'won' if last > 0 else 'lost'} {k} games in a row.", score=strength(0.5 ** k), kind='su', ptype='su', team=team, dir=(1 if last > 0 else -1)))
        # ---- rest spot: one team played yesterday (within 24 hours), the other has had 3+ days off.
        # Tested on 15 seasons: the rested team covered 56.2% (439-342), mostly in March conference tournaments.
        for tired, rested in ((h, a), (a, h)):
            Tt, Tr = byteam.get(tired), byteam.get(rested)
            if Tt is None or Tr is None or len(Tt) == 0 or len(Tr) == 0: continue
            if pd.isna(g.spread): continue          # no line, nothing to grade against
            if games_this_season.get(tired, 0) < 3 or games_this_season.get(rested, 0) < 3: continue
            gap_t = (g.t - Tt.t.iloc[-1]).total_seconds() / 86400; gap_r = (g.t - Tr.t.iloc[-1]).total_seconds() / 86400
            if 0 < gap_t <= 1.0 and gap_r >= 3.0:
                facts.append(dict(cat='rest', text=f"{tired} played yesterday and {rested} has had {int(gap_r)} days off. Since 2013, the rested team covered the spread 56.2% of the time in this spot (439-342, mostly conference tournaments in March).",
                                  score=7, kind='ats', ptype='ats', team=rested, dir=1))
        for f in facts: out.append(dict(info, **f))
    out.sort(key=lambda f: (-f['score'], f['date']))
    return out
