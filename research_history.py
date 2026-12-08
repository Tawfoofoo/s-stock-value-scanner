"""Research-only PIT selection and matched CDC event-study input builder.
No network, orders, alerts, or production imports. Dates are exchange-local ISO days.
Financial records must be original/as-filed vintages; membership intervals must
include historical additions/removals (including delisted names). A date-only filing
is usable from the NEXT calendar day, never its release day. Prices are adjusted
opens on a shared exchange session calendar; missing/delisting outcomes are rejected,
not silently discarded. Forward event returns are NOT a portfolio backtest.
"""
from datetime import date
from math import isfinite
from statistics import mean
import unittest


def day(x):
    return date.fromisoformat(x)


def pit_annual(rows, ticker, asof, count=5, minimum=3):
    cutoff = day(asof)
    if not 1 <= minimum <= count:
        raise ValueError('invalid history length')
    chosen = {}
    seen = set()
    for r in rows:
        if r['ticker'] != ticker:
            continue
        fy, filed = day(r['fiscal_end']), day(r['available_on'])
        if filed < fy:
            raise ValueError('filing before fiscal end')
        if filed >= cutoff or fy >= cutoff:
            continue
        if not r.get('source_id'):
            raise ValueError('missing filing provenance')
        if (fy, filed) in seen:
            raise ValueError('ambiguous same-day filing vintage')
        seen.add((fy, filed))
        # Latest version actually available before signal day; never a future restatement.
        if fy not in chosen or filed > day(chosen[fy]['available_on']):
            chosen[fy] = r
    years = sorted(chosen, reverse=True)
    if not years or (cutoff-years[0]).days > 550:
        raise ValueError('missing or stale statements')
    selected = [years[0]]
    for fy in years[1:count]:
        if not 330 <= (selected[-1]-fy).days <= 400:
            break
        selected.append(fy)
    if len(selected) < minimum:
        raise ValueError('insufficient consecutive fiscal years')
    return [dict(chosen[y]) for y in selected]


def members_at(intervals, asof):
    cutoff = day(asof)
    result = set()
    for r in intervals:
        start = day(r['start'])
        end = day(r['end']) if r.get('end') else None
        if end is not None and end <= start:
            raise ValueError('invalid membership interval')
        if start <= cutoff and (end is None or cutoff < end):
            if r['ticker'] in result:
                raise ValueError('overlapping membership intervals')
            result.add(r['ticker'])
    return result


def matched_events(events, sessions, opens, horizon=20, cost_bps=10):
    """Same CDC buy events, same value gate and same valid outcome sample.
    Each event: ticker, date, cdc_buy, value_pass, baseline_pass, candidate_pass.
    Caller must obtain these booleans from PIT inputs and the existing HA Open
    CDC. No new indicator. Enter next session open; exit horizon sessions later.
    Fixed horizon intentionally isolates selection; no CDC exits/portfolio NAV.
    Invalid prices in any eligible event fail the entire study, preventing silent
    omission of delisted names. Delisting settlement needs explicit data upstream.
    """
    if type(horizon) is not int or horizon < 1 or not 0 <= cost_bps < 10000:
        raise ValueError('invalid study parameters')
    days = [day(s) for s in sessions]
    if days != sorted(set(days)):
        raise ValueError('invalid session calendar')
    index = {s:i for i,s in enumerate(sessions)}
    results = {'baseline':[], 'candidate':[]}
    common = 0
    used = set()
    cost = cost_bps/10000
    for e in events:
        key = (e['ticker'],e['date'])
        if key in used:
            raise ValueError('duplicate event')
        used.add(key)
        fields = ('cdc_buy','value_pass','baseline_pass','candidate_pass')
        if not all(type(e[k]) is bool for k in fields):
            raise ValueError('explicit boolean gates required')
        if not e['cdc_buy'] or not e['value_pass'] or not (e['baseline_pass'] or e['candidate_pass']):
            continue
        i = index[e['date']]+1
        if i+horizon >= len(sessions):
            raise ValueError('incomplete forward horizon')
        p = opens.get((e['ticker'],sessions[i]))
        q = opens.get((e['ticker'],sessions[i+horizon]))
        if not all(isinstance(x,(int,float)) and not isinstance(x,bool) and isfinite(x) and x>0 for x in (p,q)):
            raise ValueError('missing outcome, including possible delisting')
        ret = (q/p)*(1-cost)**2-1
        common += 1
        for mode in results:
            if e[mode+'_pass']:
                results[mode].append(ret)
    return {'eligible_events':common, **{k:{'n':len(v),'mean_return':mean(v) if v else None} for k,v in results.items()}}


class HistoryTests(unittest.TestCase):
    def rows(self):
        return [dict(ticker='A',fiscal_end=f'{y}-12-31',available_on=f'{y+1}-03-01',source_id=str(y),fcf=y) for y in range(2021,2026)]
    def test_future_and_same_day(self):
        self.assertEqual(pit_annual(self.rows(),'A','2026-03-01')[0]['fcf'],2024)
        self.assertEqual(pit_annual(self.rows(),'A','2026-03-02')[0]['fcf'],2025)
    def test_restatement(self):
        rows=self.rows(); rows.append(dict(rows[-1],available_on='2026-06-01',source_id='amend',fcf=99))
        self.assertEqual(pit_annual(rows,'A','2026-04-01')[0]['fcf'],2025)
        self.assertEqual(pit_annual(rows,'A','2026-07-01')[0]['fcf'],99)
    def test_duplicate(self):
        rows=self.rows(); self.assertRaises(ValueError,pit_annual,rows+[rows[-1]],'A','2026-12-08')
    def test_gap(self):
        rows=self.rows(); self.assertRaises(ValueError,pit_annual,rows[:3]+rows[-1:],'A','2026-12-08')
    def test_provenance(self):
        rows=self.rows(); rows[-1]['source_id']=''; self.assertRaises(ValueError,pit_annual,rows,'A','2026-12-08')
    def test_stale(self):
        self.assertRaises(ValueError,pit_annual,self.rows(),'A','2028-12-08')
    def test_membership(self):
        rows=[dict(ticker='A',start='2020-01-01',end='2024-01-01'),dict(ticker='B',start='2024-01-01',end=None)]
        self.assertEqual(members_at(rows,'2023-12-31'),{'A'}); self.assertEqual(members_at(rows,'2024-01-01'),{'B'})
    def test_event(self):
        days=['2026-01-01','2026-01-02','2026-01-05']; e=dict(ticker='A',date=days[0],cdc_buy=True,value_pass=True,baseline_pass=True,candidate_pass=False)
        r=matched_events([e],days,{('A',days[1]):100,('A',days[2]):110},horizon=1,cost_bps=10)
        self.assertAlmostEqual(r['baseline']['mean_return'],1.1*.999**2-1); self.assertEqual(r['candidate']['n'],0)
    def test_missing_outcome(self):
        days=['2026-01-01','2026-01-02','2026-01-05']; e=dict(ticker='A',date=days[0],cdc_buy=True,value_pass=True,baseline_pass=True,candidate_pass=True)
        self.assertRaises(ValueError,matched_events,[e],days,{('A',days[1]):100},1)
    def test_no_cdc(self):
        days=['2026-01-01','2026-01-02','2026-01-05']; e=dict(ticker='A',date=days[0],cdc_buy=False,value_pass=True,baseline_pass=True,candidate_pass=True)
        self.assertEqual(matched_events([e],days,{},1)['eligible_events'],0)

if __name__=='__main__': unittest.main()
