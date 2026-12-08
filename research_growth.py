"""Research only: cross-sectional 5-year fundamental growth selection score.
Adapted from Fundamental_Growth.pdf, chapter 5. No portfolio weighting or trades.
Input records: ticker, fiscal_end, available_on, sales, gross_profit, rd.
As-filed, same units/currency; rd=None means explicitly not reported, not zero.
Universe and vintage selection are supplied externally, not inferred here.
"""
from datetime import date
from math import isfinite
from statistics import mean, pstdev
import unittest


def finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def raw_growth(rows, asof):
    cutoff = date.fromisoformat(asof)
    visible = {}
    for r in rows:
        fy, filed = (date.fromisoformat(r[k]) for k in ('fiscal_end','available_on'))
        if filed < fy:
            raise ValueError('invalid filing date')
        if filed > cutoff or fy > cutoff:
            continue
        if fy in visible:
            raise ValueError('ambiguous fiscal-year vintage')
        visible[fy] = r
    years = sorted(visible)[-6:]
    if len(years) != 6 or (cutoff-years[-1]).days > 550 or any(not 330 <= (b-a).days <= 400 for a,b in zip(years,years[1:])):
        raise ValueError('six consecutive disclosed annual observations required')
    a,b = (visible[y] for y in (years[0],years[-1]))
    if not all(finite(r[k]) for r in (a,b) for k in ('sales','gross_profit')) or a['sales'] <= 0 or b['sales'] <= 0:
        raise ValueError('invalid sales or gross profit')
    rd = None
    if a['rd'] is not None and b['rd'] is not None:
        if not all(finite(r['rd']) and r['rd'] >= 0 for r in (a,b)):
            raise ValueError('invalid R&D')
        rd = (b['rd']-a['rd'])/a['sales']
    elif a['rd'] is not None or b['rd'] is not None:
        raise ValueError('partially reported R&D; review')
    return [(b[k]-a[k])/a['sales'] for k in ('sales','gross_profit')]+[rd]


def composite(universe, asof, min_count=3):
    raw, rejected = {}, {}
    for ticker, rows in sorted(universe.items()):
        try:
            raw[ticker] = raw_growth(rows, asof)
        except (ValueError, TypeError, KeyError, OverflowError) as e:
            rejected[ticker] = str(e)
    stats = []
    for i in range(3):
        values = [v[i] for v in raw.values() if v[i] is not None]
        if len(values) < min_count:
            return {'status':'NEEDS REVIEW','reason':'insufficient cross-section','rejected':rejected,'scores':{}}
        stats.append((mean(values),pstdev(values)))
    scores = {}
    for ticker, values in raw.items():
        z = [0.0 if v is None or sd == 0 else max(-3.0,min(3.0,(v-m)/sd)) for v,(m,sd) in zip(values,stats)]
        scores[ticker] = {'score':mean(z),'sales_z':z[0],'gross_profit_z':z[1],'rd_z':z[2],'rd_missing':values[2] is None}
    return {'status':'MEASURED','scores':scores,'rejected':rejected}


def fixture(step=10, rd=True):
    return [dict(fiscal_end=f'{y}-12-31',available_on=f'{y+1}-03-01',sales=100+i*step,gross_profit=40+i*step/2,rd=5+i*step/10 if rd else None) for i,y in enumerate(range(2020,2026))]


class GrowthTests(unittest.TestCase):
    def calc(self, u=None, asof='2026-12-08'):
        return composite(u if u is not None else {'A':fixture(5),'B':fixture(10),'C':fixture(20),'D':fixture(15,False)},asof)
    def test_rank(self):
        s=self.calc()['scores']; self.assertGreater(s['C']['score'],s['A']['score'])
    def test_five_year_delta(self):
        self.assertEqual(raw_growth(fixture(),'2026-12-08'),[.5,.25,.05])
    def test_neutral_rd(self):
        s=self.calc()['scores']['D']; self.assertEqual(s['rd_z'],0); self.assertTrue(s['rd_missing'])
    def test_future(self):
        self.assertEqual(self.calc(asof='2026-02-01')['status'],'NEEDS REVIEW')
    def test_partial_rd(self):
        a=fixture(); a[-1]['rd']=None; self.assertIn('A',self.calc({'A':a,'B':fixture(),'C':fixture(20),'D':fixture(30)})['rejected'])
    def test_constant(self):
        s=self.calc({t:fixture() for t in 'ABC'})['scores']; self.assertTrue(all(v['score']==0 for v in s.values()))
    def test_clipping(self):
        u={str(i):fixture(1) for i in range(20)}; u['X']=fixture(1000); self.assertEqual(self.calc(u)['scores']['X']['sales_z'],3)
    def test_duplicate(self):
        a=fixture(); a.append(a[-1]); self.assertRaises(ValueError,raw_growth,a,'2026-12-08')
    def test_zero_sales(self):
        a=fixture(); a[0]['sales']=0; self.assertRaises(ValueError,raw_growth,a,'2026-12-08')
    def test_small_universe(self):
        self.assertEqual(self.calc({'A':fixture()})['status'],'NEEDS REVIEW')

if __name__=='__main__': unittest.main()
