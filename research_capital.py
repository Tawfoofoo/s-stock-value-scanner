"""Research-only capital efficiency and per-share cash flow metrics.
Annual inputs must be as originally disclosed, same currency and units;
shares must be split-adjusted to a common basis. No production score or CDC.
Invested capital and NOPAT are normalized upstream, not guessed here.
"""
from datetime import date
from math import isfinite
import unittest


def measure(rows, asof, sector, wacc=None):
    def review(reason):
        return {'status': 'NEEDS REVIEW', 'reason': reason}
    if sector in {'Financials', 'Bank', 'Finance', 'Real Estate', 'Infrastructure', 'REIT', 'Utilities', 'Unknown'}:
        return review('sector-specific model required')
    def finite(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)
    try:
        cutoff = date.fromisoformat(asof)
        visible = {}
        for r in rows:
            fy, filed = (date.fromisoformat(r[k]) for k in ('fiscal_end', 'available_on'))
            if filed < fy:
                return review('invalid filing date')
            if filed > cutoff or fy > cutoff:
                continue
            if fy in visible:
                return review('ambiguous filing vintage')
            visible[fy] = r
        years = sorted(visible)[-4:]
        if len(years) < 4 or (cutoff-years[-1]).days > 550 or any(not 330 <= (b-a).days <= 400 for a,b in zip(years, years[1:])):
            return review('four consecutive recent disclosed years required')
        data = [[visible[y][k] for k in ('nopat', 'invested_capital', 'ocf', 'capex', 'shares')] for y in years]
        if any(not all(finite(x) for x in r) or r[1] <= 0 or r[4] <= 0 for r in data):
            return review('missing or invalid financial inputs')
        n, ic, ocf, capex, shares = map(list, zip(*data))
        roic = [n[i]/((ic[i]+ic[i-1])/2) for i in range(1,4)]
        fcf_ps = [(o-abs(c))/s for o,c,s in zip(ocf,capex,shares)]
        span = (years[-1]-years[0]).days/365.25
        delta = ic[-1]-ic[0]
        # Avoid misleading ratios for shrinking or near-flat capital bases.
        incremental = (n[-1]-n[0])/delta if delta > .05*ic[0] else None
        valid_wacc = finite(wacc) and 0 < wacc < 1
        return {'status':'MEASURED', 'fy_end':years[-1].isoformat(),
                'roic_latest':roic[-1], 'roic_3y_mean':sum(roic)/3,
                'roic_wacc_spread':roic[-1]-wacc if valid_wacc else None,
                'incremental_roic_3y':incremental,
                'fcf_per_share_latest':fcf_ps[-1],
                'fcf_per_share_cagr':(fcf_ps[-1]/fcf_ps[0])**(1/span)-1 if min(fcf_ps)>0 else None,
                'share_count_cagr':(shares[-1]/shares[0])**(1/span)-1,
                'positive_fcf_years':sum(v>0 for v in fcf_ps),
                'flags':(['incremental capital insufficient'] if incremental is None else [])+(['WACC unavailable'] if not valid_wacc else [])}
    except (KeyError, TypeError, ValueError, OverflowError):
        return review('invalid or missing input')


def fixture():
    return [dict(fiscal_end=f'{y}-12-31', available_on=f'{y+1}-03-01', nopat=20+i*5, invested_capital=100+i*20, ocf=40+i*10, capex=-10, shares=10) for i,y in enumerate(range(2022,2026))]


class CapitalTests(unittest.TestCase):
    def calc(self, rows=None, **kwargs):
        return measure(fixture() if rows is None else rows, kwargs.get('asof','2026-12-08'), kwargs.get('sector','Technology'), kwargs.get('wacc',.10))
    def test_roic(self):
        self.assertAlmostEqual(self.calc()['roic_latest'],35/150)
    def test_incremental(self):
        self.assertAlmostEqual(self.calc()['incremental_roic_3y'],.25)
    def test_spread(self):
        self.assertAlmostEqual(self.calc()['roic_wacc_spread'],35/150-.10)
    def test_dilution(self):
        a=fixture(); a[-1]['shares']=20
        self.assertLess(self.calc(a)['fcf_per_share_cagr'],self.calc()['fcf_per_share_cagr'])
        self.assertGreater(self.calc(a)['share_count_cagr'],0)
    def test_shrinking_capital(self):
        a=fixture(); a[-1]['invested_capital']=90
        self.assertIsNone(self.calc(a)['incremental_roic_3y'])
    def test_future_filing(self):
        self.assertEqual(self.calc(asof='2026-02-01')['status'],'NEEDS REVIEW')
    def test_duplicate(self):
        a=fixture(); self.assertEqual(self.calc(a+[a[-1]])['status'],'NEEDS REVIEW')
    def test_missing(self):
        a=fixture(); a[0]['shares']=None; self.assertEqual(self.calc(a)['status'],'NEEDS REVIEW')
    def test_negative_fcf(self):
        a=fixture(); a[1]['ocf']=-1; self.assertIsNone(self.calc(a)['fcf_per_share_cagr'])
    def test_bank(self):
        self.assertEqual(self.calc(sector='Financials')['status'],'NEEDS REVIEW')
    def test_missing_wacc(self):
        self.assertIsNone(self.calc(wacc=None)['roic_wacc_spread'])
    def test_gap(self):
        self.assertEqual(self.calc(fixture()[1:])['status'],'NEEDS REVIEW')

if __name__ == '__main__':
    unittest.main()
