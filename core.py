"""Core engine: fetch data, build features, match rules, make picks, grade picks."""
import json, os, re, time, urllib.request, urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import numpy as np, pandas as pd

BASE = "https://api.collegebasketballdata.com"
HERE = Path(__file__).resolve().parent
POWER = {'ACC', 'Big Ten', 'Big 12', 'SEC', 'Big East', 'Pac-12'}
RULES = json.load(open(HERE / 'rules.json'))
GAME_KEYS = ['id', 'season', 'status', 'startDate', 'homeTeam', 'awayTeam', 'homeConference', 'awayConference',
             'homePoints', 'awayPoints', 'neutralSite', 'conferenceGame']


def season_for(now):
    return now.year + 1 if now.month >= 10 else now.year


def season_start(season):
    return date(season - 1, 11, 1)


# ------------------------------------------------------------------ fetching
def api_get(endpoint, key, params, tries=4):
    url = f"{BASE}/{endpoint}?{urllib.parse.urlencode(params)}"
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "cbb-picks"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(5 * (k + 1))


def compact_line(x):
    """One row from /lines -> small dict (average over books, same as the research)."""
    L = x.get('lines') or []
    def avg(k):
        v = [i[k] for i in L if i.get(k) is not None]
        return float(np.mean(v)) if v else None
    ml = [(i['homeMoneyline'], i['awayMoneyline']) for i in L if i.get('homeMoneyline') is not None and i.get('awayMoneyline') is not None]
    sp = [i['spread'] for i in L if i.get('spread') is not None]; tt = [i['overUnder'] for i in L if i.get('overUnder') is not None]
    return dict(gameId=x['gameId'], spread=avg('spread'), total=avg('overUnder'), hml=ml[0][0] if ml else None, aml=ml[0][1] if ml else None, nbooks=len(L),
                smin=min(sp) if sp else None, smax=max(sp) if sp else None, tmin=min(tt) if tt else None, tmax=max(tt) if tt else None)


def compact_stats(rows):
    out = []
    for r in rows:
        if r.get('conference') is None:
            continue
        try:
            out.append(dict(team=r['team'], games=r['games'], pace=r['pace'], fgp=r['teamStats']['fieldGoals']['pct'],
                            dfgp=r['opponentStats']['fieldGoals']['pct'], oefg=r['opponentStats']['fourFactors']['effectiveFieldGoalPct'],
                            to=r['teamStats']['fourFactors']['turnoverRatio']))
        except Exception:
            continue
    return out


def fetch_update(state, key, now):
    """Adds new/changed games+lines (and the newest Sunday stats) to the saved state."""
    season = season_for(now); today = now.date()
    first = not state['games']
    start = season_start(season) if first else max(season_start(season), today - timedelta(days=12))
    last = today + timedelta(days=3)
    games = {g['id']: g for g in state['games']}
    lines = {int(k): v for k, v in state['lines'].items()}
    while start <= last:
        stop = min(start + timedelta(days=13), last)
        w = {"startDateRange": f"{start}T00:00:00Z", "endDateRange": f"{stop}T23:59:59Z"}
        print(f"  games+lines {start} to {stop}")
        for r in api_get("games", key, w):
            games[r['id']] = {k: r.get(k) for k in GAME_KEYS}
        time.sleep(0.5)
        for r in api_get("lines", key, w):
            c = compact_line(r)
            if c['spread'] is not None or c['total'] is not None:
                lines[c['gameId']] = c
        time.sleep(0.5)
        start = stop + timedelta(days=1)
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    if state['stats'].get('asOf') != str(sunday):
        print(f"  team stats through {sunday}")
        rows = api_get("stats/team/season", key, {"season": season, "seasonType": "regular",
                       "startDateRange": f"{season_start(season)}T00:00:00Z", "endDateRange": f"{sunday}T23:59:59Z"})
        c = compact_stats(rows)
        if c:
            state['stats'] = dict(asOf=str(sunday), rows=c)
    state['games'] = list(games.values()); state['lines'] = {str(k): v for k, v in lines.items()}
    return state


# ------------------------------------------------------------------ building the table
def build_G(state, now):
    season = season_for(now)
    G = pd.DataFrame(state['games'])
    G['t'] = pd.to_datetime(G.startDate, utc=True)
    G = G[G.season == season].drop_duplicates('id')
    Ln = pd.DataFrame(list(state['lines'].values()), columns=['gameId', 'spread', 'total', 'hml', 'aml', 'nbooks', 'smin', 'smax', 'tmin', 'tmax']).rename(columns={'gameId': 'id'})
    G = G.merge(Ln.drop_duplicates('id'), on='id', how='left')
    nowt = pd.Timestamp(now)
    G['upcoming'] = (G.status == 'scheduled') & (G.t > nowt - pd.Timedelta(hours=36)) & (G.spread.notna() | G.total.notna())
    G = G[((G.status == 'final') & G.homePoints.notna()) | G.upcoming].copy()
    G['neutral'] = G.neutralSite.fillna(False).astype(bool); G['conf'] = G.conferenceGame.fillna(False).astype(bool)
    G['m'] = G.homePoints - G.awayPoints; G['tot'] = G.homePoints + G.awayPoints
    T = pd.DataFrame(state['stats'].get('rows', []))
    cols = ('sg', 'pace_rank', 'pace_rank_fast', 'fgp', 'dfgp', 'def', 'to_p')
    if len(T):
        T = T.rename(columns={'games': 'sg'})
        T['pace_rank'] = T.pace.rank(method='min'); T['pace_rank_fast'] = len(T) + 1 - T.pace_rank
        T['def'] = T.oefg.rank(pct=True); T['to_p'] = T.to.rank(pct=True)
    for side, col in (('h', 'homeTeam'), ('a', 'awayTeam')):
        if len(T):
            X = T[['team'] + list(cols)].rename(columns={c: f'{side}_{c}' for c in cols}).rename(columns={'team': col})
            G = G.merge(X, on=col, how='left')
        else:
            for c in cols: G[f'{side}_{c}'] = np.nan
        for c in cols: G.loc[~G.upcoming, f'{side}_{c}'] = np.nan
    G = G.sort_values(['t', 'id']).reset_index(drop=True); G['ov'] = G.tot - G.total
    Lg = pd.concat([pd.DataFrame(dict(id=G.id, t=G.t, season=G.season, team=G.homeTeam, ov=G.ov)),
                    pd.DataFrame(dict(id=G.id, t=G.t, season=G.season, team=G.awayTeam, ov=G.ov))]).sort_values(['team', 't', 'id'])
    gg = Lg.groupby(['team', 'season']); Lg['gno'] = gg.cumcount(); Lg['last_ov'] = gg.ov.shift(1)
    Lg['rest'] = (Lg.groupby('team').t.diff().dt.total_seconds() / 86400).where(Lg.gno >= 1)
    for side, col in (('h', 'homeTeam'), ('a', 'awayTeam')):
        X = Lg[['id', 'team', 'last_ov', 'rest']].rename(columns={'team': col, 'last_ov': side + '_last_ov', 'rest': side + '_rest'})
        G = G.merge(X, on=['id', col], how='left')
    return G


# ------------------------------------------------------------------ features (same definitions as the research)
def side_rows(G):
    G = G.copy()
    G['cover_h'] = np.sign(G.m + G.spread)
    def side(df, home):
        p = 'home' if home else 'away'; o = 'away' if home else 'home'; s1 = 'h' if home else 'a'; s2 = 'a' if home else 'h'
        return pd.DataFrame(dict(id=df.id, t=df.t, season=df.season, team=df[p + 'Team'], opp=df[o + 'Team'], home=int(home),
            margin=(df.m if home else -df.m), cover=(df.cover_h if home else -df.cover_h), ov=(df.tot - df.total),
            conf=df[p + 'Conference'], oconf=df[o + 'Conference'], tl=(df.spread if home else -df.spread), total=df.total,
            neutral=df.neutral, confgame=df.conf, sd_def=df[s1 + '_def'], sd_to=df[s1 + '_to_p'], sd_pr=df[s1 + '_pace_rank'], sd_pf=df[s1 + '_pace_rank_fast'],
            od_def=df[s2 + '_def'], od_to=df[s2 + '_to_p'], od_pr=df[s2 + '_pace_rank'], od_pf=df[s2 + '_pace_rank_fast'],
            win=((df.m > 0) if home else (df.m < 0)).astype(float).where(df.m.notna())))
    L = pd.concat([side(G, True), side(G, False)]).sort_values(['team', 't', 'id']).reset_index(drop=True)
    g = L.groupby('team'); gs = L.groupby(['team', 'season'])
    L['gno'] = gs.cumcount()
    def prev(col, k=1): return g[col].shift(k).where(L.gno >= k)
    L['last_margin'] = prev('margin'); L['last_cover'] = prev('cover'); L['last2_cover'] = prev('cover', 2)
    L['last_home'] = prev('home'); L['last_ov'] = prev('ov')
    L['w1'] = prev('win'); L['w2'] = prev('win', 2); L['w3'] = prev('win', 3)
    L['rest'] = (g.t.diff().dt.total_seconds() / 86400).where(L.gno >= 1)
    cv = L.cover.where(L.cover != 0)
    L['cov10'] = cv.groupby([L.team, L.season]).transform(lambda s: (s.shift(1) > 0).astype(float).where(s.shift(1).notna()).rolling(10, min_periods=8).mean())
    FE = ['last_margin', 'last_cover', 'last2_cover', 'last_home', 'last_ov', 'w1', 'w2', 'w3', 'rest', 'cov10', 'gno']
    M = L.set_index(['id', 'team'])[FE]
    S = L[L.tl.notna()].copy()
    T = M.reindex(list(zip(S.id, S.team))); O = M.reindex(list(zip(S.id, S.opp)))
    for f in FE:
        S['t_' + f] = T[f].values; S['o_' + f] = O[f].values
    S['power'] = S.conf.isin(POWER); S['opower'] = S.oconf.isin(POWER); S['month'] = S.t.dt.month
    return S.reset_index(drop=True)


def atoms_side(S):
    A = {}; A['home'] = S.home == 1; A['road'] = (S.home == 0) & (~S.neutral); A['neutral'] = S.neutral
    A['conf game'] = S.confgame; A['non-conf game'] = ~S.confgame
    tl = S.tl
    for n, m in [('fav 12+', tl <= -12), ('fav 7-12', (tl > -12) & (tl <= -7)), ('fav 3-7', (tl > -7) & (tl <= -3)), ('fav under 3', (tl > -3) & (tl < 0)),
                 ('dog under 3', (tl >= 0) & (tl < 3)), ('dog 3-7', (tl >= 3) & (tl < 7)), ('dog 7-12', (tl >= 7) & (tl < 12)), ('dog 12+', tl >= 12)]: A['line: ' + n] = m
    tt = S.total
    for n, m in [('total under 128', tt < 128), ('total 128-137', (tt >= 128) & (tt < 137)), ('total 137-146', (tt >= 137) & (tt < 146)), ('total 146-155', (tt >= 146) & (tt < 155)), ('total 155+', tt >= 155)]: A[n] = m
    A['power vs power'] = S.power & S.opower; A['power vs non-power'] = S.power & ~S.opower; A['non-power vs power'] = ~S.power & S.opower; A['non-power vs non-power'] = ~S.power & ~S.opower
    for pre, who in (('t_', 'team'), ('o_', 'opponent')):
        A[f'{who} won last game'] = S[pre + 'w1'] == 1; A[f'{who} lost last game'] = S[pre + 'w1'] == 0
        A[f'{who} won last 3'] = (S[pre + 'w1'] == 1) & (S[pre + 'w2'] == 1) & (S[pre + 'w3'] == 1)
        A[f'{who} lost last 2'] = (S[pre + 'w1'] == 0) & (S[pre + 'w2'] == 0)
        A[f'{who} won last by 15+'] = S[pre + 'last_margin'] >= 15; A[f'{who} lost last by 15+'] = S[pre + 'last_margin'] <= -15
        A[f'{who} covered last game'] = S[pre + 'last_cover'] > 0; A[f'{who} failed to cover last game'] = S[pre + 'last_cover'] < 0
        A[f'{who} covered last 2'] = (S[pre + 'last_cover'] > 0) & (S[pre + 'last2_cover'] > 0); A[f'{who} failed to cover last 2'] = (S[pre + 'last_cover'] < 0) & (S[pre + 'last2_cover'] < 0)
        A[f'{who} ATS 70%+ last 10'] = S[pre + 'cov10'] >= .7; A[f'{who} ATS 30% or less last 10'] = S[pre + 'cov10'] <= .3
        A[f'{who} rest 2 days or less'] = S[pre + 'rest'] <= 2; A[f'{who} rest 5+ days'] = S[pre + 'rest'] >= 5
        A[f'{who} played last game away'] = S[pre + 'last_home'] == 0; A[f'{who} played last game at home'] = S[pre + 'last_home'] == 1
        A[f'{who} last game went Over by 10+'] = S[pre + 'last_ov'] >= 10; A[f'{who} last game went Under by 10+'] = S[pre + 'last_ov'] <= -10
    A['team top-quarter defense'] = S.sd_def <= .25; A['opponent top-quarter defense'] = S.od_def <= .25
    A['team bottom-quarter defense'] = S.sd_def >= .75; A['opponent bottom-quarter defense'] = S.od_def >= .75
    A['team few turnovers (top quarter)'] = S.sd_to <= .25; A['opponent few turnovers (top quarter)'] = S.od_to <= .25
    A['team fast pace (top 100)'] = S.sd_pf <= 100; A['team slow pace (bottom 100)'] = S.sd_pr <= 100
    A['opponent fast pace (top 100)'] = S.od_pf <= 100; A['opponent slow pace (bottom 100)'] = S.od_pr <= 100
    A['early season (<6 games)'] = S.t_gno < 6; A['late season (20+ games)'] = S.t_gno >= 20
    for n, mm in [('Nov', [11]), ('Dec', [12]), ('Jan', [1]), ('Feb', [2]), ('Mar', [3, 4])]: A['month: ' + n] = S.month.isin(mm)
    return pd.DataFrame({k: v.fillna(False).astype(bool) for k, v in A.items()})


def atoms_game(H):
    A = {}; tt = H.total
    for n, m in [('total under 128', tt < 128), ('total 128-137', (tt >= 128) & (tt < 137)), ('total 137-146', (tt >= 137) & (tt < 146)), ('total 146-155', (tt >= 146) & (tt < 155)), ('total 155+', tt >= 155)]: A[n] = m
    A['conf game'] = H.conf; A['non-conf game'] = ~H.conf; A['neutral site'] = H.neutral
    sp = H.spread.abs()
    A['close line (under 4)'] = sp < 4; A['mid line (4-9)'] = (sp >= 4) & (sp < 9); A['big line (9+)'] = sp >= 9
    hp = H.homeConference.isin(POWER); ap = H.awayConference.isin(POWER)
    A['both power'] = hp & ap; A['neither power'] = ~hp & ~ap; A['one power'] = hp ^ ap
    A['both fast (top 120)'] = (H.h_pace_rank_fast <= 120) & (H.a_pace_rank_fast <= 120); A['both slow (bottom 120)'] = (H.h_pace_rank <= 120) & (H.a_pace_rank <= 120)
    A['fast vs slow'] = ((H.h_pace_rank_fast <= 120) & (H.a_pace_rank <= 120)) | ((H.a_pace_rank_fast <= 120) & (H.h_pace_rank <= 120))
    A['both allow 46%+ shooting'] = (H.h_dfgp >= 46) & (H.a_dfgp >= 46); A['both allow under 42% shooting'] = (H.h_dfgp < 42) & (H.a_dfgp < 42)
    A['both last games Over'] = (H.h_last_ov > 0) & (H.a_last_ov > 0); A['both last games Under'] = (H.h_last_ov < 0) & (H.a_last_ov < 0)
    A['last games combined Over by 20+'] = (H.h_last_ov + H.a_last_ov) >= 20; A['last games combined Under by 20+'] = (H.h_last_ov + H.a_last_ov) <= -20
    A['either on 2 days rest or less'] = (H.h_rest <= 2) | (H.a_rest <= 2); A['both rested 5+ days'] = (H.h_rest >= 5) & (H.a_rest >= 5)
    A['early season (<6 games)'] = (H.h_sg < 6) | (H.a_sg < 6)
    mo = H.t.dt.month
    for n, mm in [('Nov', [11]), ('Dec', [12]), ('Jan', [1]), ('Feb', [2]), ('Mar', [3, 4])]: A['month: ' + n] = mo.isin(mm)
    return pd.DataFrame({k: v.fillna(False).astype(bool) for k, v in A.items()})


# ------------------------------------------------------------------ picks
def rule_card(r):
    a, b, c = r['stages']['discovery'], r['stages']['validation'], r['stages']['test']
    return dict(id=r['id'], text=r['text'], rec=f"{c[0]}-{c[1]}", pct=round(100 * c[0] / (c[0] + c[1]), 1),
                allrec=f"{a[0] + b[0] + c[0]}-{a[1] + b[1] + c[1]}")


MIN_FORM_GAMES = 8
OPP_WEAK = -1.0     # opponent's average margin this season at or below this counts as a weak opponent
TIER = {1: (5, 'Games matching 1 of these rules won 53.8% over 10,506 past bets.'),
        2: (7, 'Games matching 2 rules won 57.6% over 2,312 past bets.'),
        3: (8, 'Games matching 3 or more rules won 59.5% over 697 past bets.')}

GRADE = {4: (50.9, 2735), 5: (54.5, 4007), 6: (54.8, 3654), 7: (58.7, 1734), 8: (57.3, 954), 9: (60.3, 383), 10: (60.4, 48)}


def make_picks(G, paused=()):
    S = side_rows(G); H = G[G.total.notna()].copy().reset_index(drop=True)
    S = S.sort_values(['team', 't', 'id']).reset_index(drop=True)
    AS = atoms_side(S); AG = atoms_game(H)
    up_ids = set(G[G.upcoming].id)
    ats = [r for r in RULES if r['kind'] == 'ATS' and str(r['id']) not in paused]; unders = [r for r in RULES if r['kind'] == 'Under' and str(r['id']) not in paused]
    inup = S.id.isin(up_ids).values
    # team's against-the-spread record so far this season (only finished games count)
    S = S.sort_values(['team', 't', 'id']).reset_index(drop=True); inup = S.id.isin(up_ids).values
    _cv = S.cover.where(S.cover != 0)
    S['sn'] = _cv.groupby([S.team, S.season]).transform(lambda s: s.shift(1).expanding().count())
    S['sw'] = _cv.groupby([S.team, S.season]).transform(lambda s: (s.shift(1) > 0).astype(float).where(s.shift(1).notna()).expanding().sum())
    S['sm'] = S.groupby(['team', 'season']).margin.transform(lambda s: s.shift(1).expanding().mean())
    S['smn'] = S.groupby(['team', 'season']).margin.transform(lambda s: s.shift(1).expanding().count())
    _form = {(int(i), t): (m, n) for i, t, m, n in zip(S.id, S.team, S.sm, S.smn)}
    hit = {}
    for r in ats:
        m = inup.copy()
        for n in r['atoms']: m &= AS[n].values
        for j in np.where(m)[0]: hit.setdefault(j, []).append(r)
    byid = {}
    for j, rs in hit.items(): byid.setdefault(int(S.id[j]), []).append((j, rs))
    gi = G.set_index('id'); picks = []
    def common(g):
        return dict(matchup=f"{g.awayTeam} at {g.homeTeam}" + (' (neutral site)' if g.neutral else ''), conf=g.homeConference or 'Other',
                    date=str(g.t.tz_convert('America/New_York').date()), tip=g.t.isoformat())
    for gid, items in byid.items():
        if len(items) > 1: continue                      # both sides flagged: skip the game
        j, rs = items[0]; g = gi.loc[gid]; side = S.loc[j]; n = min(len(rs), 3); sc, hist = TIER[n]
        tl = float(side.tl); line = 'PK' if tl == 0 else f"{tl:+g}"
        rng = None
        if pd.notna(g.smin) and pd.notna(g.smax):
            lo, hi = (g.smin, g.smax) if side.team == g.homeTeam else (-g.smax, -g.smin)
            if lo != hi: rng = f"{lo:+g} to {hi:+g}"
        form = None; ftext = None
        if side.sn >= MIN_FORM_GAMES:
            w_, l_ = int(side.sw), int(side.sn - side.sw); pct_ = w_ / (w_ + l_)
            ftext = f"{side.team} is {w_}-{l_} against the spread this season ({round(100 * pct_)}%)."
            form = 'cold' if pct_ < .5 else 'hot'
            sc = max(1, min(10, sc + (1 if form == 'cold' else -1)))
        oweak = None; otext = None
        om, on_ = _form.get((int(gid), side.opp), (np.nan, 0))
        if on_ >= MIN_FORM_GAMES and pd.notna(om):
            oweak = bool(om <= OPP_WEAK)
            otext = f"{side.opp} has {'lost' if om < 0 else 'won'} by {abs(om):.1f} points per game on average this season."
            if oweak: sc = max(1, min(10, sc + 1))
        if sc in GRADE: hist = f"Spread picks with this grade ({sc}) won {GRADE[sc][0]}% over {GRADE[sc][1]:,} past bets" + (" (small sample)." if GRADE[sc][1] < 100 else ".")
        picks.append(dict(kind='ats', id=int(gid), pick=f"{side.team} {line}", team=side.team, pickconf=side.conf if isinstance(side.conf, str) else 'Other',
                          line=tl, range=rng, score=sc, n=len(rs), hist=hist, form=form, formText=ftext, oweak=oweak, oppText=otext, rules=[rule_card(r) for r in rs], **common(g)))
    inupH = H.id.isin(up_ids).values
    for r in unders:
        m = inupH.copy()
        for n in r['atoms']: m &= AG[n].values
        for j in np.where(m)[0]:
            g = H.loc[j]; ex = next((p for p in picks if p['kind'] == 'ou' and p['id'] == int(g.id)), None)
            if ex: ex['rules'].append(rule_card(r)); ex['n'] += 1
            else:
                rng = f"{g.tmin:g} to {g.tmax:g}" if pd.notna(g.tmin) and pd.notna(g.tmax) and g.tmin != g.tmax else None
                picks.append(dict(kind='ou', id=int(g.id), pick=f"Under {g.total:g}", team='', pickconf=g.homeConference or 'Other', line=float(g.total), range=rng, score=5, n=1,
                                  hist='These Under rules won 54.0% to 55.7% over the past 15 seasons.', rules=[rule_card(r)], **common(g)))
    for p in picks:
        if p['kind'] == 'ou':
            p['score'] = {1: 5, 2: 7}.get(p['n'], 8)
    picks.sort(key=lambda p: (-p['score'], -p['n'], -float(np.mean([r['pct'] for r in p['rules']]))))
    return picks, len(up_ids)


# ------------------------------------------------------------------ the running record
def update_log(log, picks, G, now):
    have = {(e['id'], e['kind']) for e in log}
    for p in picks:
        if (p['id'], p['kind']) not in have:
            log.append(dict(id=p['id'], kind=p['kind'], pick=p['pick'], team=p['team'], line=p['line'], matchup=p['matchup'], date=p['date'], tip=p['tip'],
                            score=p['score'], n=p['n'], form=p.get('form'), oweak=p.get('oweak'), conf=p['conf'], rules=[r['id'] for r in p['rules']], seen=now.isoformat(), result=None))
    gi = G.drop_duplicates('id').set_index('id')
    for e in log:
        if 'conf' not in e and e['id'] in gi.index: e['conf'] = gi.loc[e['id'], 'homeConference'] or 'Other'
        if e['result'] is not None: continue
        if e['id'] in gi.index and gi.loc[e['id'], 'status'] == 'final' and pd.notna(gi.loc[e['id'], 'homePoints']):
            g = gi.loc[e['id']]
            if e['kind'] == 'ats':
                mg = (g.m if e['team'] == g.homeTeam else -g.m); v = mg + e['line']
            else:
                v = e['line'] - g.tot
            e['result'] = 'W' if v > 0 else ('L' if v < 0 else 'P')
            e['final'] = f"{g.awayTeam} {int(g.awayPoints)}, {g.homeTeam} {int(g.homePoints)}"
        elif (now - datetime.fromisoformat(e['tip'])).days >= 10:
            e['result'] = 'V'        # never finished (postponed or cancelled): not counted
    return log


def record(log):
    def tally(es):
        w = sum(e['result'] == 'W' for e in es); l = sum(e['result'] == 'L' for e in es); p = sum(e['result'] == 'P' for e in es)
        return dict(w=w, l=l, p=p, pct=round(100 * w / (w + l), 1) if w + l else None, units=round(w * 100 / 110 - l, 2))
    done = [e for e in log if e['result'] in ('W', 'L', 'P')]
    out = dict(all=tally(done), pending=sum(e['result'] is None for e in log))
    for k in ('ats', 'ou'): out[k] = tally([e for e in done if e['kind'] == k])
    out['tier'] = {str(t): tally([e for e in done if min(e['n'], 3) == t]) for t in (1, 2, 3)}
    out['opp'] = {'weak': tally([e for e in done if e['kind'] == 'ats' and e.get('oweak') is True]), 'other': tally([e for e in done if e['kind'] == 'ats' and e.get('oweak') is False])}
    out['strong'] = tally([e for e in done if e['score'] >= 7])
    out['form'] = {k: tally([e for e in done if e['kind'] == 'ats' and e.get('form') == k]) for k in ('cold', 'hot')}
    def grp(key):
        d = {}
        for e in done: d.setdefault(key(e), []).append(e)
        return {k: dict(ats=tally([e for e in v if e['kind'] == 'ats']), ou=tally([e for e in v if e['kind'] == 'ou']), all=tally(v)) for k, v in sorted(d.items())}
    out['bymonth'] = grp(lambda e: e['date'][:7]); out['byconf'] = grp(lambda e: e.get('conf') or 'Other')
    out['bydate'] = {k: v for k, v in list(grp(lambda e: e['date']).items())[-7:]}
    out['byrule'] = {str(r['id']): tally([e for e in done if r['id'] in e.get('rules', [])]) for r in RULES}
    return out


def infer_trend(t):
    """Early log entries were saved before we stored the team, direction and kind. Rebuild them from the sentence."""
    s = t.get('text', ''); m = None
    import re
    if (m := re.match(r"^The total went (Over|Under) in \d+ of their last \d+ meetings", s)):
        return dict(ptype='ou', team='', dir=1 if m.group(1) == 'Over' else -1, kind='ou')
    if (m := re.match(r"^(.+?) covered the spread in \d+ of the last \d+ meetings", s)):
        return dict(ptype='ats', team=m.group(1), dir=1, kind='ats')
    if (m := re.match(r"^(.+?) has won the last \d+ meetings in a row", s)):
        return dict(ptype='su', team=m.group(1), dir=1, kind='su')
    if (m := re.match(r"^(.+?) has (covered|failed to cover) the spread in \d+ straight games", s)):
        return dict(ptype='ats', team=m.group(1), dir=1 if m.group(2) == 'covered' else -1, kind='ats')
    if (m := re.match(r"^(.+?) has seen the total go (Over|Under) in \d+ straight games", s)):
        return dict(ptype='ou', team='', dir=1 if m.group(2) == 'Over' else -1, kind='ou')
    if (m := re.match(r"^(.+?) has (won|lost) \d+ games in a row", s)):
        return dict(ptype='su', team=m.group(1), dir=1 if m.group(2) == 'won' else -1, kind='su')
    return None


def grade_trends(tlog, G):
    """A trend 'held' if it continued in the next game (same team covers / same direction on the total / same team wins)."""
    gi = G.drop_duplicates('id').set_index('id')
    for t in tlog:
        if 'ptype' not in t:
            inf = infer_trend(t)
            if inf: t.update(inf); t['backfilled'] = True
        if t.get('result') is not None or 'ptype' not in t: continue
        if t['id'] in gi.index:       # old entries did not save the line: use the latest line we have for that game
            if t.get('tt') is None and pd.notna(gi.loc[t['id'], 'total']): t['tt'] = float(gi.loc[t['id'], 'total'])
            if t.get('sp') is None and pd.notna(gi.loc[t['id'], 'spread']): t['sp'] = float(gi.loc[t['id'], 'spread'])
        if t['id'] in gi.index and gi.loc[t['id'], 'status'] == 'final' and pd.notna(gi.loc[t['id'], 'homePoints']):
            g = gi.loc[t['id']]; home = t['team'] == g.homeTeam
            if t['ptype'] == 'ou':
                v = (g.tot - t['tt']) if t.get('tt') is not None else None
            elif t['ptype'] == 'ats':
                v = ((g.m + t['sp']) if home else (-g.m - t['sp'])) if t.get('sp') is not None else None
            else:
                v = g.m if home else -g.m
            t['result'] = 'V' if v is None else ('P' if v == 0 else ('W' if v * t['dir'] > 0 else 'L'))
    return tlog


def trend_record(tlog):
    def tally(es):
        w = sum(e['result'] == 'W' for e in es); l = sum(e['result'] == 'L' for e in es); p = sum(e['result'] == 'P' for e in es)
        return dict(w=w, l=l, p=p, pct=round(100 * w / (w + l), 1) if w + l else None)
    done_all = [e for e in tlog if e.get('result') in ('W', 'L', 'P')]
    done = [e for e in done_all if e.get('cat') != 'rest']      # rest spots are tracked on their own so the older trend numbers stay as they were
    out = dict(rest=tally([e for e in done_all if e.get('cat') == 'rest']), all=tally(done), h2h=tally([e for e in done if e['cat'] == 'h2h']), streak=tally([e for e in done if e['cat'] == 'streak']),
               ou=tally([e for e in done if e.get('ptype') == 'ou']), ats=tally([e for e in done if e.get('ptype') == 'ats']), su=tally([e for e in done if e.get('ptype') == 'su']),
               over=tally([e for e in done if e.get('ptype') == 'ou' and e.get('dir', 0) > 0]), under=tally([e for e in done if e.get('ptype') == 'ou' and e.get('dir', 0) < 0]))
    def grp(key):
        d = {}
        for e in done: d.setdefault(key(e), []).append(e)
        return {k: dict(all=tally(v), ou=tally([e for e in v if e.get('ptype') == 'ou']), ats=tally([e for e in v if e.get('ptype') == 'ats']),
                        su=tally([e for e in v if e.get('ptype') == 'su'])) for k, v in sorted(d.items())}
    def size(e):
        sp = e.get('sp')
        if sp is None: return None
        return 'big' if abs(sp) >= 10 else ('mid' if abs(sp) >= 5 else 'close')
    out['bysize'] = {b: dict(all=tally([e for e in done if size(e) == b]), su=tally([e for e in done if size(e) == b and e.get('ptype') == 'su']),
                             ats=tally([e for e in done if size(e) == b and e.get('ptype') == 'ats']), ou=tally([e for e in done if size(e) == b and e.get('ptype') == 'ou']))
                     for b in ('big', 'mid', 'close')}
    out['bymonth'] = grp(lambda e: e['date'][:7]); out['byconf'] = grp(lambda e: e.get('conf') or 'Other')
    out['bydate'] = {k: v for k, v in list(grp(lambda e: e['date']).items())[-7:]}
    return out


# ------------------------------------------------------------------ live record shown under each Crazy Trend
def _trend_bucket(ts):
    """ts = the trend team's spread (positive = underdog, negative = favorite)."""
    if ts > 0:
        return 'underdog by ' + ('0.5-3.5' if ts < 4 else '4-9.5' if ts < 10 else '10-14.5' if ts < 15 else '15+')
    f = -ts
    return 'favorite by ' + ('15+' if f >= 15 else '10-14.5' if f >= 10 else '7-9.5' if f >= 7 else '3.5-6.5' if f >= 3.5 else '0-3')


LONG_NOTES = {   # 15-season tests (see the Record tab notes); only the ones that were actually tested
    ('streak', 1, 'underdog'): '15 seasons: an underdog on an 8+ game win streak covered 45.9% (277-327).',
    ('h2h', 1, 'all'): '15 seasons: a team that won 5+ straight meetings covered 49.9%, no edge beyond the line.',
    ('streak', -1, 'all'): '15 seasons: a team on an 8+ game losing streak covered 51.0%; as a 10-14.5 point underdog it covered 56.1%.',
}


def annotate_trends(trend_list, tlog, G):
    """Add t['live'] to each trend: the live record of that kind of trend at that spread size, from trends_log."""
    gi = G.drop_duplicates('id').set_index('id')
    stats = {}; kinds = {}
    seen = set()
    for e in tlog:
        if e.get('result') not in ('W', 'L', 'P') or e.get('cat') == 'rest': continue
        k = (e['id'], e.get('team'), e['text'])
        if k in seen: continue
        seen.add(k)
        key = (e['cat'], e.get('ptype'), e.get('dir'))
        if e.get('ptype') != 'su':
            r = stats.setdefault((key, None), dict(w=0, l=0)); r['w'] += e['result'] == 'W'; r['l'] += e['result'] == 'L'; continue
        if e.get('sp') is None or e['id'] not in gi.index: continue
        g = gi.loc[e['id']]
        if g.status != 'final' or pd.isna(g.homePoints): continue
        home = e['team'] == g.homeTeam
        ts = e['sp'] if home else -e['sp']; m = g.m if home else -g.m
        r = stats.setdefault((key, _trend_bucket(ts)), dict(w=0, l=0, cw=0, cl=0))
        r['w'] += e['result'] == 'W'; r['l'] += e['result'] == 'L'
        v = m + ts
        if v != 0:
            held = (v > 0) == (e['dir'] > 0)
            r['cw'] += held; r['cl'] += not held
    for t in trend_list:
        key = (t['cat'], t.get('ptype'), t.get('dir'))
        if t.get('ptype') != 'su':
            r = stats.get((key, None))
            if r and r['w'] + r['l']:
                t['live'] = dict(text=f"Live this season, this kind of trend held {r['w']}-{r['l']}." + (' Only a few games so far.' if r['w'] + r['l'] < 20 else ''))
            continue
        if t.get('sp') is None or not t.get('team'): continue
        home = t['team'] == t.get('home')
        ts = t['sp'] if home else -t['sp']; b = _trend_bucket(ts)
        r = stats.get((key, b), dict(w=0, l=0, cw=0, cl=0)); n = r['w'] + r['l']
        win = t['dir'] > 0
        kind = 'win streak' if t['cat'] == 'streak' and win else ('head-to-head win streak' if t['cat'] == 'h2h' else 'losing streak')
        pre = f"Live this season ({kind}, team is {'an' if ts > 0 else 'a'} {b}): "
        if win: txt = pre + f"won outright {r['w']}-{r['l']}, covered the spread {r['cw']}-{r['cl']}."
        else: txt = pre + f"lost outright in {r['w']} of {n} games, covered the spread in {r['cl']} of {r['cw'] + r['cl']}."
        if n == 0: txt = f"Live this season ({kind}, team is {'an' if ts > 0 else 'a'} {b}): no games yet at this spread size."
        elif n < 20: txt += f" Only {n} game{'s' if n != 1 else ''} so far."
        note = LONG_NOTES.get((t['cat'], t['dir'], 'underdog' if ts > 0 else 'x')) or LONG_NOTES.get((t['cat'], t['dir'], 'all'))
        t['live'] = dict(text=txt + ((' ' + note) if note else ''))
    return trend_list


# ------------------------------------------------------------------ daily Cheat Sheet tab
def _rids(e):
    return [r['id'] if isinstance(r, dict) else r for r in (e.get('rules') or [])]


CHEAT_ROWS = [   # key, group, label, test on one spread pick
    ('s7', 'strong', '7+ graded spread picks', lambda e: e['score'] >= 7),
    ('s7d4', 'strong', '7+ underdog, +4 to +9.5', lambda e: e['score'] >= 7 and 4 <= e['line'] < 10),
    ('s7d10', 'strong', '7+ underdog, +10 to +29.5', lambda e: e['score'] >= 7 and 10 <= e['line'] < 30),
    ('s7d30', 'strong', '7+ underdog, +30 or more', lambda e: e['score'] >= 7 and e['line'] >= 30),
    ('s7f10', 'strong', '7+ favorite, under 10 points', lambda e: e['score'] >= 7 and -10 < e['line'] < 0),
    ('scold', 'strong', 'Cold team picks (under 50% against the spread)', lambda e: e.get('form') == 'cold'),
    ('sr15', 'strong', 'Rule 15 on the Rules tab', lambda e: 14 in _rids(e)),
    ('w6', 'weak', 'Picks graded 6 or lower', lambda e: e['score'] <= 6),
    ('w7f10', 'weak', '7+ favorite, 10 or more points', lambda e: e['score'] >= 7 and e['line'] <= -10),
    ('w7s4', 'weak', '7+ picks with a spread under 4', lambda e: e['score'] >= 7 and abs(e['line']) < 4),
    ('whot', 'weak', 'Hot team picks (50%+ against the spread)', lambda e: e.get('form') == 'hot'),
    ('wopp', 'weak', 'Weak-opponent tiebreaker', lambda e: e.get('oweak') is True),
]
CHEAT_TESTED = [
    'Team has gone Over 6+ straight, game goes Over: 52.4% (795-723). Not an edge. Live Over trends are running higher, so treat them as a side bet.',
    'Underdogs cover 49.5% to 51.4% at every spread size. Favorites of 15+ cover 48% to 50%. The edge is in the pick, not the spread size.',
    'Head-to-head streaks (5+ meetings): the streak team covers 49.9%. No edge.',
    'Losing streak of 8+ games: the team covers 51.0%. As a 10 to 14.5 point underdog it covered 56.1% (308-237).',
    'Fade an 8+ game win-streak underdog at +4 or more (bet the favorite on the spread): 56.0% (177-139).',
    'Rest spot: the rested team covers 56.2% (439-342), mostly in March conference tournaments.',
]
CHEAT_ALT = [[0, 50], [3, 62], [5, 70], [7, 76], [10, 83], [15, 91]]


def _cheat_conf(n, group, pct):
    if group == 'weak': return 'Skip' if pct is not None and pct < 50 else 'Watch'
    return 'Low' if n < 15 else ('Medium' if n < 50 else 'Good')


def cheat_sheet(log, tlog, G, picks, trend_list, clog=None):
    clog = clog if clog is not None else []
    """Live record for each cheat-sheet group, plus which of today's picks and trends fall in each one."""
    graded = [e for e in log if e.get('kind') == 'ats' and e.get('result') in ('W', 'L')]
    today = [p for p in picks if p.get('kind') == 'ats']
    rows = []; tags = {id(p): dict(strong=[], weak=[]) for p in today}
    for key, group, label, test in CHEAT_ROWS:
        w = sum(1 for e in graded if test(e) and e['result'] == 'W'); l = sum(1 for e in graded if test(e) and e['result'] == 'L')
        n = w + l; pct = round(100 * w / n, 1) if n else None
        hit = [p for p in today if test(p)]
        for p in hit: tags[id(p)][group].append(f'{label} ({w}-{l})')
        rows.append(dict(key=key, group=group, label=label, w=w, l=l, n=n, pct=pct, conf=_cheat_conf(n, group, pct), today=[p['pick'] for p in hit]))
    # the fade: an underdog on an 8+ game win streak, at +4 or more. The bet is the favorite on the spread.
    gi = G.drop_duplicates('id').set_index('id'); fw = fl = 0; seen = set()
    for e in tlog:
        if e.get('cat') != 'streak' or e.get('ptype') != 'su' or e.get('dir') != 1 or e.get('sp') is None or e['id'] not in gi.index: continue
        k = (e['id'], e['team'])
        if k in seen: continue
        seen.add(k); g = gi.loc[e['id']]
        if g.status != 'final' or pd.isna(g.homePoints): continue
        home = e['team'] == g.homeTeam; ts = e['sp'] if home else -e['sp']; m = g.m if home else -g.m
        if ts < 4 or m + ts == 0: continue
        if m + ts > 0: fl += 1
        else: fw += 1
    fade_today = []
    for t in trend_list:
        if t.get('cat') == 'streak' and t.get('ptype') == 'su' and t.get('dir') == 1 and t.get('sp') is not None and t.get('team'):
            ts = t['sp'] if t['team'] == t.get('home') else -t['sp']
            if ts >= 4:
                opp = t.get('home') if t['team'] == t.get('away') else t.get('away')
                fade_today.append(f"{opp} -{ts:g} (fade {t['team']}, {t['text'].split(' has ')[1].rstrip('.')})")
    n = fw + fl; pct = round(100 * fw / n, 1) if n else None
    rows.insert(7, dict(key='fade', group='strong', label='Fade: underdog on an 8+ game win streak at +4 or more (bet the favorite on the spread)', w=fw, l=fl, n=n, pct=pct, conf='Low' if n < 15 else 'Medium', today=fade_today))
    picks_out = [dict(id=p['id'], team=p['team'], line=p['line'], pick=p['pick'], matchup=p.get('matchup', ''), tip=p.get('tip'), score=p['score'], strong=tags[id(p)]['strong'], weak=tags[id(p)]['weak']) for p in today]
    picks_out.sort(key=lambda x: (len(x['weak']) - len(x['strong']), -x['score']))
    for i, x in enumerate(picks_out): x['rank'] = i + 1
    totals = _cheat_totals(picks, tlog, trend_list); mls = _cheat_ml(tlog, G, trend_list); mltab = _ml_table(tlog, G)
    clog = _cheat_top1(clog, picks_out, totals, mls, G)
    return dict(rows=rows, picks=picks_out, totals=totals, ml=mls, mlTable=mltab, top1=_cheat_top1_summary(clog), tested=CHEAT_TESTED, alt=CHEAT_ALT), clog


def _tz_date(tip):
    from zoneinfo import ZoneInfo
    return datetime.fromisoformat(tip).astimezone(ZoneInfo('America/Chicago')).strftime('%Y-%m-%d')


def _tot_bucket(tt):
    return 'under 135' if tt < 135 else '135-145' if tt < 145 else '145-155' if tt < 155 else '155+'


def _cheat_totals(picks, tlog, trend_list):
    """Point totals, ranked: Over/Under trends and Under picks, by the live record of that kind of trend at that total size."""
    st = {}; seen = set()
    for e in tlog:
        if e.get('ptype') != 'ou' or e.get('result') not in ('W', 'L') or e.get('tt') is None or e.get('cat') == 'rest': continue
        k = (e['id'], e.get('team'), e['text'])
        if k in seen: continue
        seen.add(k); r = st.setdefault((e['dir'], _tot_bucket(e['tt'])), [0, 0]); r[0 if e['result'] == 'W' else 1] += 1
    out = {}
    for t in trend_list:
        if t.get('ptype') != 'ou' or t.get('tt') is None or t.get('cat') == 'rest': continue
        b = _tot_bucket(t['tt']); w, l = st.get((t['dir'], b), [0, 0]); n = w + l
        side = 'Over' if t['dir'] > 0 else 'Under'
        x = out.setdefault((t['id'], t['dir']), dict(id=t['id'], side=side, line=t['tt'], matchup=t['matchup'], tip=t['tip'], why=[], bucket=b, w=w, l=l, n=n, pct=round(100 * w / n, 1) if n else None, kind='trend', dir=t['dir']))
        x['why'].append(t['text']); x['score'] = max(x.get('score', 0), t.get('score', 0))
    lst = list(out.values())
    for p in picks:
        if p.get('kind') == 'ou':
            lst.append(dict(id=p['id'], side='Under', line=None, matchup=p.get('matchup', ''), tip=p.get('tip'), why=[p['pick']], bucket='system pick', w=0, l=0, n=0, pct=None, kind='pick', dir=-1))
    for x in lst:
        x['conf'] = 'Low' if x['n'] < 15 else 'Medium' if x['n'] < 50 else 'Good'
        x['flag'] = 'Skip: this kind has lost live' if x['pct'] is not None and x['pct'] < 50 and x['n'] >= 8 else ''
    lst.sort(key=lambda x: (x['flag'] != '', x['n'] < 5, -(x['pct'] or 0), -x.get('score', 0), -x['n']))
    for i, x in enumerate(lst): x['rank'] = i + 1
    return lst


def _imp(o):
    return 100 / (o + 100) if o > 0 else -o / (-o + 100)


ML_BIG = 10      # favorites by this many points or more sit at the bottom of the moneyline list and can never be its #1


def _ml_stats(tlog, G):
    """Live moneyline record of each kind of trend by spread size: {(dir, bucket): [held, failed]}. Win streaks and head-to-head streaks are counted together."""
    gi = G.drop_duplicates('id').set_index('id'); st = {}; seen = set()
    for e in tlog:
        if e.get('ptype') != 'su' or e.get('result') not in ('W', 'L') or e.get('sp') is None or e['id'] not in gi.index or e.get('cat') == 'rest': continue
        k = (e['id'], e.get('team'), e['text'])
        if k in seen: continue
        seen.add(k); g = gi.loc[e['id']]; ts = e['sp'] if e['team'] == g.homeTeam else -e['sp']
        r = st.setdefault((e['dir'], _trend_bucket(ts)), [0, 0]); r[0 if e['result'] == 'W' else 1] += 1
    return st


def _ml_table(tlog, G):
    """The win-streak table by spread size (moneyline record and spread record), the same rows as the Cheat sheet."""
    gi = G.drop_duplicates('id').set_index('id'); seen = set(); rows = {}
    order = ['favorite by 15+', 'favorite by 10-14.5', 'favorite by 7-9.5', 'favorite by 3.5-6.5', 'favorite by 0-3', 'underdog']
    for e in tlog:
        if e.get('ptype') != 'su' or e.get('dir') != 1 or e.get('result') not in ('W', 'L') or e.get('sp') is None or e['id'] not in gi.index or e.get('cat') == 'rest': continue
        k = (e['id'], e.get('team'), e['text'])
        if k in seen: continue
        seen.add(k); g = gi.loc[e['id']]
        if g.status != 'final' or pd.isna(g.homePoints): continue
        home = e['team'] == g.homeTeam; ts = e['sp'] if home else -e['sp']; m = g.m if home else -g.m
        b = _trend_bucket(ts); b = 'underdog' if b.startswith('underdog') else b
        r = rows.setdefault(b, [0, 0, 0, 0]); r[0 if e['result'] == 'W' else 1] += 1
        if m + ts != 0: r[2 if m + ts > 0 else 3] += 1
    lab = lambda b: ('Streak team is an underdog' if b == 'underdog' else 'Streak team is a ' + b)
    return [dict(label=lab(b), w=rows[b][0], l=rows[b][1], cw=rows[b][2], cl=rows[b][3]) for b in order if b in rows]


def _cheat_ml(tlog, G, trend_list):
    """Moneylines, ranked by the chance the team wins (the market price with the vig taken out). Live record = how that kind of trend has gone."""
    gi = G.drop_duplicates('id').set_index('id'); st = _ml_stats(tlog, G)
    out = {}
    for t in trend_list:
        if t.get('ptype') != 'su' or t.get('cat') == 'rest' or t.get('sp') is None or not t.get('team') or t['id'] not in gi.index: continue
        g = gi.loc[t['id']]
        if pd.isna(g.get('hml')) or pd.isna(g.get('aml')): continue
        ph, pa = _imp(g.hml), _imp(g.aml); tot = ph + pa
        trend_home = t['team'] == t['home']; ts = t['sp'] if trend_home else -t['sp']
        fade = t['dir'] > 0 and ts > 0                # underdog on a win streak: bet the other team
        bet_home = (not trend_home) if fade else (trend_home if t['dir'] > 0 else not trend_home)
        bet = t['home'] if bet_home else t['away']; bet_ts = (t['sp'] if bet_home else -t['sp'])
        if bet_ts > 0: continue                      # only teams favored on the spread; underdog streaks are a fade, see the spread list
        w, l = st.get((t['dir'], _trend_bucket(ts)), [0, 0]); n = w + l
        if fade: w, l = l, w                           # the fade wins when the streak team loses
        price = int(g.hml if bet_home else g.aml)
        x = out.setdefault((t['id'], bet), dict(id=t['id'], team=bet, matchup=t['matchup'], tip=t['tip'], price=price, prob=round(100 * (ph if bet_home else pa) / tot, 1), why=[], recs=[], spread=-bet_ts))
        x['why'].append(('Fade: ' if fade else '') + t['text']); x['recs'].append(f"{w}-{l}" if n else 'no games yet')
        x['n'] = min(x.get('n', 999), n)
        mm = re.search(r'(won|lost) (\d+) games in a row', t['text'])
        if mm and t['dir'] > 0 and not fade and mm.group(1) == 'won': x['fstreak'] = max(x.get('fstreak', 0), int(mm.group(2)))
        if mm and t['dir'] < 0 and mm.group(1) == 'lost': x['ostreak'] = max(x.get('ostreak', 0), int(mm.group(2)))
        x.setdefault('buckets', []).append(('Fade: ' if fade else '') + ('Losing-streak team' if t['dir'] < 0 else 'Streak team') + (' is an ' if ts > 0 else ' is a ') + _trend_bucket(ts) + f' ({w}-{l})')
        if 'bw' not in x or (w + 1) / (n + 2) > (x['bw'] + 1) / (x['bn'] + 2): x['bw'], x['bn'] = w, n
    lst = list(out.values())
    for x in lst:
        x['note'] = 'Favorite by 10+, pays little' if x['spread'] >= ML_BIG else ('Near-lock, pays very little' if x['prob'] >= 85 else '')
        x['conf'] = 'Low' if x.get('n', 0) < 15 else 'Medium'
        x['rate'] = max(round(100 * (x['bw'] + 1) / (x['bn'] + 2), 1), 0)     # live win rate of the trend at this spread size (adds one win and one loss so tiny samples do not look perfect)
    # live record of the trend at this spread size first (favorites by 10+ are at the bottom); ties go to the bigger favorite, then the favorite's win streak, then the opponent's losing streak
    lst.sort(key=lambda x: (x['note'] != '', -x['rate'], -int(x['spread']), -x.get('fstreak', 0), -x.get('ostreak', 0)))
    for i, x in enumerate(lst): x['rank'] = i + 1
    return lst


def _cheat_top1(clog, spreads, totals, mls, G):
    """Keep the #1 pick of each list for each game day, then grade it. A day's #1 is frozen once its game has tipped."""
    now = datetime.now(timezone.utc).isoformat()
    gi = G.drop_duplicates('id').set_index('id')
    best = {}
    if spreads: best['spread'] = spreads[0]
    if totals: best['total'] = totals[0]
    if mls: best['ml'] = mls[0]
    for cat, p in best.items():
        if not p.get('tip'): continue
        d = _tz_date(p['tip'])
        e = next((x for x in clog if x['date'] == d and x['cat'] == cat), None)
        if e and e['tip'] <= now: continue           # frozen
        new = dict(date=d, cat=cat, id=p['id'], tip=p['tip'], result=None,
                   label=p['pick'] if cat == 'spread' else (f"{p['side']} {p['line']:g} ({p['matchup']})" if cat == 'total' and p.get('line') is not None else (f"{p['team']} moneyline" if cat == 'ml' else p['matchup'])))
        if cat == 'spread': new.update(team=p['team'], line=p['line'])
        if cat == 'total': new.update(dir=p['dir'], tt=p.get('line'))
        if cat == 'ml': new.update(team=p['team'])
        if e: clog[clog.index(e)] = new
        else: clog.append(new)
    for e in clog:
        if e.get('result') is not None or e['id'] not in gi.index: continue
        g = gi.loc[e['id']]
        if g.status != 'final' or pd.isna(g.homePoints): continue
        if e['cat'] == 'total':
            if e.get('tt') is None: e['result'] = 'V'; continue
            v = (g.tot - e['tt']) * e['dir']
        else:
            m = g.m if e['team'] == g.homeTeam else -g.m
            v = m + e['line'] if e['cat'] == 'spread' else m
        e['result'] = 'P' if v == 0 else ('W' if v > 0 else 'L')
    return clog


def _cheat_top1_summary(clog):
    out = {}
    for cat in ('spread', 'total', 'ml'):
        g = [e for e in clog if e['cat'] == cat and e.get('result') in ('W', 'L')]
        w = sum(e['result'] == 'W' for e in g); l = len(g) - w
        out[cat] = dict(w=w, l=l, pct=round(100 * w / (w + l), 1) if g else None)
    out['recent'] = sorted([e for e in clog if e.get('result')], key=lambda e: e['tip'], reverse=True)[:30]
    out['today'] = sorted([e for e in clog if not e.get('result')], key=lambda e: e['tip'])
    return out


# ------------------------------------------------------------------ monthly review (runs on the 1st of each month)
WATCH_MIN, WATCH_BELOW = 40, 45.0      # a rule with 40+ graded picks under 45% goes on the watch list
PAUSE_MIN, PAUSE_BELOW = 100, 45.0     # 100+ graded picks under 45%: the rule is paused (picks stop, record stays)
FORM_MIN = 100                          # graded picks needed in BOTH cold and hot groups before the tie-breaker is judged
SYS_WARN_MIN, SYS_WARN_BELOW = 150, 48.0
SYS_ALERT_MIN, SYS_ALERT_BELOW = 300, 50.0


def rule_status(t, paused):
    n = t['w'] + t['l']
    if paused: return 'paused'
    if n >= WATCH_MIN and t['pct'] is not None and t['pct'] < WATCH_BELOW: return 'watch'
    if n < 30: return 'too early'
    return 'active'


def monthly_review(log, rstate, now):
    rec = record(log); paused = rstate.setdefault('paused', {}); changes = rstate.setdefault('changes', [])
    today = str(now.date()); events = []
    for r in RULES:
        t = rec['byrule'][str(r['id'])]; n = t['w'] + t['l']
        if str(r['id']) not in paused and n >= PAUSE_MIN and t['pct'] is not None and t['pct'] < PAUSE_BELOW:
            paused[str(r['id'])] = dict(since=today, record=f"{t['w']}-{t['l']}", pct=t['pct'])
            events.append(f"PAUSED rule {r['id'] + 1} ({r['kind']}): {t['w']}-{t['l']} ({t['pct']}%) over {n} graded picks. It will no longer produce picks. {r['text']}")
    a = rec['all']; n = a['w'] + a['l']
    if n >= SYS_ALERT_MIN and a['pct'] < SYS_ALERT_BELOW:
        events.append(f"SYSTEM ALERT: overall {a['w']}-{a['l']} ({a['pct']}%) over {n} graded picks, below 50%. The rules may not be working. Stop betting real money and let's review.")
    elif n >= SYS_WARN_MIN and a['pct'] < SYS_WARN_BELOW:
        events.append(f"SYSTEM WARNING: overall {a['w']}-{a['l']} ({a['pct']}%) over {n} graded picks, below the 52.4% break-even by a wide margin. Keep paper-betting only.")
    fc, fh = rec['form']['cold'], rec['form']['hot']; nc, nh = fc['w'] + fc['l'], fh['w'] + fh['l']
    if nc >= FORM_MIN and nh >= FORM_MIN and fc['pct'] is not None and fh['pct'] is not None and fc['pct'] <= fh['pct']:
        events.append(f"TIE-BREAKER NOT WORKING: teams cold against the spread went {fc['w']}-{fc['l']} ({fc['pct']}%) and hot teams went {fh['w']}-{fh['l']} ({fh['pct']}%). Cold teams were supposed to do better. Time to review the tie-breaker.")
    ow, oo = rec['opp']['weak'], rec['opp']['other']; nw, no_ = ow['w'] + ow['l'], oo['w'] + oo['l']
    if nw >= FORM_MIN and no_ >= FORM_MIN and ow['pct'] is not None and oo['pct'] is not None and ow['pct'] <= oo['pct']:
        events.append(f"TIE-BREAKER NOT WORKING: picks against a weak opponent went {ow['w']}-{ow['l']} ({ow['pct']}%) and other picks went {oo['w']}-{oo['l']} ({oo['pct']}%). Weak-opponent picks were supposed to do better. Time to review the tie-breaker.")
    for e in events: changes.append(dict(date=today, text=e))
    rstate['lastReview'] = today
    L = [f"# Monthly review {today}", "", f"Overall: {a['w']}-{a['l']}" + (f" ({a['pct']}%)" if a['pct'] is not None else '') + f", {a['units']:+.1f} units at -110. Break-even is 52.4%. Picks still waiting for scores: {rec['pending']}.", ""]
    for k, name in (('1', '1 rule matched (score 5)'), ('2', '2 rules matched (score 7)'), ('3', '3+ rules matched (score 8)')):
        t = rec['tier'][k]; L.append(f"- {name}: {t['w']}-{t['l']}" + (f" ({t['pct']}%)" if t['pct'] is not None else ''))
    L += ["", f"Tie-breaker check (cold vs hot against the spread; judged once both groups have {FORM_MIN}+ graded picks): cold {fc['w']}-{fc['l']}" + (f" ({fc['pct']}%)" if fc['pct'] is not None else '') + f", hot {fh['w']}-{fh['l']}" + (f" ({fh['pct']}%)." if fh['pct'] is not None else '.')]
    L += ["", f"Tie-breaker check 2 (weak opponent vs other): weak {ow['w']}-{ow['l']}" + (f" ({ow['pct']}%)" if ow['pct'] is not None else '') + f", other {oo['w']}-{oo['l']}" + (f" ({oo['pct']}%)." if oo['pct'] is not None else '.')]
    L += ["", "## What changed this month", ""] + ([f"- {e}" for e in events] if events else ["- Nothing. No rule met the pause rules and the system is not below the warning lines."])
    L += ["", "## Rules", "", "| # | Type | Record | Status |", "|---|---|---|---|"]
    for r in RULES:
        t = rec['byrule'][str(r['id'])]; L.append(f"| {r['id'] + 1} | {r['kind']} | {t['w']}-{t['l']} | {rule_status(t, str(r['id']) in paused)} |")
    L += ["", f"A single rule only matches about 45 games a season, so most rules will say 'too early' for a long time. Pause rule: {PAUSE_MIN}+ graded picks under {PAUSE_BELOW:g}%. Watch rule: {WATCH_MIN}+ under {WATCH_BELOW:g}%. New rules are never added automatically."]
    return rstate, '\n'.join(L), events
