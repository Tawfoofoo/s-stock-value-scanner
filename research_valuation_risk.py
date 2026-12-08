"""Research only: full-path reverse DCF and accounting diagnostics.
Rates are decimals; cash flows and enterprise value use identical currency/units.
No score, execution signal, network access or production integration.
"""
from datetime import date
from math import isfinite
import unittest


def finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def reverse_dcf(ev, revenue, margin, terminal_margin, wacc, terminal_g,
                years=10, lower=-.5, upper=1.0):
    """Solve constant revenue CAGR with linearly changing FCFF margins.
    Includes every explicit-period FCFF and a Gordon terminal value.
    FCFF margins must already reflect taxes and reinvestment.
    """
    def review(reason):
        return {'status': 'NEEDS REVIEW', 'reason': reason}
    if not all(finite(x) for x in (ev,revenue,margin,terminal_margin,wacc,terminal_g,lower,upper)):
        return review('missing or invalid inputs')
    if not (ev>0 and revenue>0 and 0<=margin<=1 and 0<terminal_margin<=1 and
            0<=terminal_g<wacc<1 and wacc-terminal_g>=.005 and
            isinstance(years,int) and not isinstance(years,bool) and 1<=years<=30 and -1<lower<upper<=2):
        return review('invalid or unstable assumptions')
    def value(g):
        flows = [revenue*(1+g)**t*(margin+(terminal_margin-margin)*t/years)/(1+wacc)**t
                 for t in range(1,years+1)]
        tv = revenue*(1+g)**years*(1+terminal_g)*terminal_margin/(wacc-terminal_g)/(1+wacc)**years
        return sum(flows)+tv, tv
    if not value(lower)[0]<=ev<=value(upper)[0]:
        return review('implied growth outside search bounds')
    lo,hi=lower,upper
    for _ in range(100):
        mid=(lo+hi)/2
        if value(mid)[0]<ev: lo=mid
        else: hi=mid
    g=(lo+hi)/2
    v,tv=value(g)
    return {'status':'MEASURED','implied_revenue_cagr':g,'implied_terminal_revenue':revenue*(1+g)**years,
            'reconstructed_ev':v,'terminal_value_share':tv/v,
            'relative_error':abs(v-ev)/ev}


def accounting_flags(rows, asof, sector='General'):
    """Three consecutive as-filed annual records; diagnostics, not fraud claims.
    Inputs: fiscal_end, available_on, revenue, net_income, ocf, capex,
    receivables, assets. All financial amounts use consistent units.
    Thresholds are research hypotheses, not production gates.
    """
    def review(reason): return {'status':'NEEDS REVIEW','reason':reason}
    if sector in {'Bank','Finance','Financials','Infrastructure','REIT','Real Estate','Unknown'}:
        return review('sector-specific model required')
    try:
        cutoff=date.fromisoformat(asof); visible={}
        for r in rows:
            fy,filed=(date.fromisoformat(r[k]) for k in ('fiscal_end','available_on'))
            if filed<fy: return review('invalid filing date')
            if fy>cutoff or filed>cutoff: continue
            if fy in visible: return review('ambiguous filing vintage')
            visible[fy]=r
        years=sorted(visible)[-3:]
        if len(years)!=3 or (cutoff-years[-1]).days>550 or any(not 330<=(b-a).days<=400 for a,b in zip(years,years[1:])):
            return review('three consecutive recent disclosed years required')
        a,b,c=(visible[y] for y in years)
        keys=('revenue','net_income','ocf','capex','receivables','assets')
        if any(not all(finite(r[k]) for k in keys) or r['revenue']<=0 or r['assets']<=0 or r['receivables']<0 for r in (a,b,c)):
            return review('missing or invalid financial inputs')
        fcf=lambda r:r['ocf']-abs(r['capex'])
        dso=lambda prev,r:365*(prev['receivables']+r['receivables'])/2/r['revenue']
        old,new=dso(a,b),dso(b,c)
        accrual=(c['net_income']-c['ocf'])/((b['assets']+c['assets'])/2)
        flags=[]
        if c['revenue']>a['revenue'] and fcf(c)<=fcf(a): flags.append('revenue_growth_without_fcf_growth')
        if new-old>10: flags.append('dso_increase_gt_10_days')
        if accrual>.10: flags.append('accrual_ratio_gt_10pct')
        if c['net_income']>0 and c['ocf']<=0: flags.append('positive_profit_nonpositive_ocf')
        return {'status':'MEASURED','flags':flags,'dso_latest':new,'dso_change_days':new-old,
                'accrual_ratio':accrual,'fcf_latest':fcf(c),'fy_end':years[-1].isoformat()}
    except (TypeError, ValueError, KeyError, OverflowError):
        return review('invalid or missing input')


def fixture():
    return [dict(fiscal_end=f'{y}-12-31',available_on=f'{y+1}-03-01',revenue=100+i*10,
                 net_income=15+i,ocf=20+i*2,capex=-5,receivables=10+i,assets=100+i*5)
            for i,y in enumerate(range(2023,2026))]


class ResearchTests(unittest.TestCase):
    def test_reverse_recovers_known_growth(self):
        g=.12; r=100; w=.10; m=.20; t=.025; n=10
        ev=sum(r*(1+g)**i*m/(1+w)**i for i in range(1,n+1))+r*(1+g)**n*m*(1+t)/(w-t)/(1+w)**n
        result=reverse_dcf(ev,r,m,m,w,t)
        self.assertAlmostEqual(result['implied_revenue_cagr'],g)
        self.assertLess(result['relative_error'],1e-12)
    def test_higher_ev(self):
        self.assertGreater(reverse_dcf(600,100,.2,.2,.1,.025)['implied_revenue_cagr'],reverse_dcf(400,100,.2,.2,.1,.025)['implied_revenue_cagr'])
    def test_wacc(self):
        self.assertGreater(reverse_dcf(500,100,.2,.2,.12,.025)['implied_revenue_cagr'],reverse_dcf(500,100,.2,.2,.1,.025)['implied_revenue_cagr'])
    def test_margin(self):
        self.assertLess(reverse_dcf(500,100,.2,.3,.1,.025)['implied_revenue_cagr'],reverse_dcf(500,100,.2,.2,.1,.025)['implied_revenue_cagr'])
    def test_invalid_spread(self): self.assertEqual(reverse_dcf(500,100,.2,.2,.03,.03)['status'],'NEEDS REVIEW')
    def test_outside_bounds(self): self.assertEqual(reverse_dcf(1e20,100,.2,.2,.1,.025)['status'],'NEEDS REVIEW')
    def test_negative_margin(self): self.assertEqual(reverse_dcf(500,100,-.2,.2,.1,.025)['status'],'NEEDS REVIEW')
    def test_normal(self): self.assertEqual(accounting_flags(fixture(),'2026-12-08')['flags'],[])
    def test_cash_divergence(self):
        a=fixture(); a[-1]['ocf']=-1
        self.assertIn('revenue_growth_without_fcf_growth',accounting_flags(a,'2026-12-08')['flags'])
        self.assertIn('positive_profit_nonpositive_ocf',accounting_flags(a,'2026-12-08')['flags'])
    def test_dso(self):
        a=fixture(); a[-1]['receivables']=40
        self.assertIn('dso_increase_gt_10_days',accounting_flags(a,'2026-12-08')['flags'])
    def test_accrual(self):
        a=fixture(); a[-1]['net_income']=50
        self.assertIn('accrual_ratio_gt_10pct',accounting_flags(a,'2026-12-08')['flags'])
    def test_future(self): self.assertEqual(accounting_flags(fixture(),'2026-02-01')['status'],'NEEDS REVIEW')
    def test_missing(self):
        a=fixture(); a[-1]['receivables']=None
        self.assertEqual(accounting_flags(a,'2026-12-08')['status'],'NEEDS REVIEW')
    def test_duplicate(self):
        a=fixture(); self.assertEqual(accounting_flags(a+[a[-1]],'2026-12-08')['status'],'NEEDS REVIEW')
    def test_bank(self): self.assertEqual(accounting_flags(fixture(),'2026-12-08','Bank')['status'],'NEEDS REVIEW')

if __name__=='__main__': unittest.main()
