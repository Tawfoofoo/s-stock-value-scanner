"""Research-only capital efficiency coverage, not production ROIC.
Capital proxy = (assets - liabilities) + DebtCurrent + LongTermDebtNoncurrent
                - CashAndCashEquivalentsAtCarryingValue.
Not lease/short-term-investment/other operating adjustment normalized.
Tax rate sensitivity (21%, 25%) is assumed, not actual company tax or WACC.
ROCE (EBIT / capital employed) is separately labeled and never fills missing ROIC.
"""
import argparse
import json
import sqlite3
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from math import isfinite
from pathlib import Path

TAGS={
 'ebit':'OperatingIncomeLoss',
 'assets':'Assets',
 'liabilities':'Liabilities',
 'current_liabilities':'LiabilitiesCurrent',
 'cash':'CashAndCashEquivalentsAtCarryingValue',
 'current_debt':'DebtCurrent',
 'noncurrent_debt':'LongTermDebtNoncurrent',
}
# The fixed benchmark contains no standalone banks, REITs or utilities;
# exclude the two auto issuers with material captive finance operations.
EXCLUDED_CIK={'37996','1467858'}
CAPITAL_FIELDS=('ebit','assets','liabilities','cash','current_debt','noncurrent_debt')
EMPLOYED_FIELDS=('ebit','assets','current_liabilities')


def observations(facts, asof):
    cutoff=date.fromisoformat(asof)
    groups=defaultdict(lambda:defaultdict(set))
    gaap=facts['facts']['us-gaap']
    for field, tag in TAGS.items():
        for x in gaap.get(tag,{}).get('units',{}).get('USD',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                end,filed=(date.fromisoformat(x[k]) for k in ('end','filed'))
                accn=x['accn']; val=x['val']
                if not end<=filed<cutoff or not isinstance(accn,str) or not accn: continue
                if isinstance(val,bool) or not isinstance(val,(float,int)) or not isfinite(val): continue
                if field=='ebit':
                    if not 330<=(end-date.fromisoformat(x['start'])).days<=400: continue
                elif x.get('start'): continue
                groups[(end,filed,accn)][field].add(val)
            except (KeyError,TypeError,ValueError): continue
    return groups


def series(groups, asof, method):
    fields=CAPITAL_FIELDS if method=='debt_equity_proxy' else EMPLOYED_FIELDS
    anchor=[k for k,g in groups.items() if g['ebit']]
    if not anchor: return [],'no annual operating income'
    latest=max(k[0] for k in anchor)
    if (date.fromisoformat(asof)-latest).days>550: return [],'stale annual income'
    # Do not silently substitute a prior filing for the newest income period.
    anchor_date=max(k[1] for k in anchor if k[0]==latest)
    latest_keys=[k for k in anchor if k[:2]==(latest,anchor_date)]
    if len(latest_keys)!=1: return [],'ambiguous latest vintage'
    eligible=defaultdict(list)
    for k,g in groups.items():
        if not all(len(g[f])==1 for f in fields): continue
        v={f:next(iter(g[f])) for f in fields}
        if any(v[f]<0 for f in fields if f!='ebit'): continue
        if method=='debt_equity_proxy':
            if v['cash']>v['assets'] or v['current_debt']+v['noncurrent_debt']>v['liabilities']: continue
            capital=v['assets']-v['liabilities']+v['current_debt']+v['noncurrent_debt']-v['cash']
        else:
            capital=v['assets']-v['current_liabilities']
        if capital<=0: continue
        eligible[k[0]].append((k,capital,v['ebit']))
    recent=[r for r in eligible.get(latest,[]) if r[0]==latest_keys[0]]
    if len(recent)!=1: return [],'latest exact filing lacks valid capital inputs'
    chosen=[recent[0]]
    for fy in sorted((d for d in eligible if d<latest),reverse=True):
        if len(chosen)==4: break
        if not 330<=(chosen[-1][0][0]-fy).days<=400: break
        newest=max(r[0][1] for r in eligible[fy])
        options=[r for r in eligible[fy] if r[0][1]==newest]
        if len(options)!=1: break
        chosen.append(options[0])
    return chosen,'' if len(chosen)>=2 else 'need two consecutive annual capital balances'


def metrics(rows,method):
    if len(rows)<2: raise ValueError('need two years')
    ratios=[a[2]/((a[1]+b[1])/2) for a,b in zip(rows,rows[1:])]
    latest=ratios[0]
    incremental=None
    if len(rows)==4 and rows[0][1]-rows[-1][1]>.05*rows[-1][1]:
        incremental=(rows[0][2]-rows[-1][2])/(rows[0][1]-rows[-1][1])
    base={'years':len(rows),'latest_fy':rows[0][0][0].isoformat(),
          'provenance':[{'fiscal_end':k[0].isoformat(),'filed':k[1].isoformat(),'accession':k[2],
                         'capital':cap,'ebit':ebit} for k,cap,ebit in rows]}
    if method=='debt_equity_proxy':
        base.update(pretax_return_on_proxy=latest,
                    roic_proxy_tax21=latest*.79,roic_proxy_tax25=latest*.75,
                    roic_proxy_3y_mean_tax21=sum(ratios)/3*.79 if len(ratios)==3 else None,
                    incremental_roic_proxy_tax21=incremental*.79 if incremental is not None else None,
                    wacc_spread=None)
    else:
        base.update(roce=latest,incremental_roce=incremental)
    return base


def measure(facts,asof):
    out={'cik':str(facts['cik']),'company':facts.get('entityName','')}
    if str(facts['cik']) in EXCLUDED_CIK:
        return {**out,'status':'SECTOR REVIEW','reason':'captive finance operations'}
    groups=observations(facts,asof)
    for method in ('debt_equity_proxy','capital_employed'):
        rows,reason=series(groups,asof,method)
        out[method]={'status':'MEASURED PROXY',**metrics(rows,method)} if len(rows)>=2 else {'status':'NEEDS REVIEW','reason':reason}
    out['status']='RESEARCH'
    return out


def audit(path,asof):
    if not path.is_file(): raise FileNotFoundError('cache missing')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        rows=[measure(json.loads(p),asof) for (p,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik')]
    report={'asof':asof,'cached':len(rows),'sector_review':sum(r['status']=='SECTOR REVIEW' for r in rows),'rows':rows}
    for method,inc in (('debt_equity_proxy','incremental_roic_proxy_tax21'),('capital_employed','incremental_roce')):
        a=[r[method] for r in rows if method in r]
        ready=[v for v in a if v['status']=='MEASURED PROXY']
        report[method]={'measured':len(ready),'incremental_measured':sum(v[inc] is not None for v in ready),
                        'review_reasons':dict(Counter(v['reason'] for v in a if v['status']=='NEEDS REVIEW'))}
    report['note']='Unnormalized capital proxies only; assumed taxes; no WACC, full ROIC, rankings or return test.'
    return report


class CapitalProxyTests(unittest.TestCase):
    def fixture(self):
        facts={}
        for f,t in TAGS.items():
            vals=[]
            for i,y in enumerate(range(2022,2026)):
                v={'ebit':20+i*5,'assets':200+i*20,'liabilities':100,'current_liabilities':50,
                   'cash':10,'current_debt':10,'noncurrent_debt':40}[f]
                x={'end':f'{y}-12-31','filed':f'{y+1}-03-01','accn':str(y),'form':'10-K','val':v}
                if f=='ebit': x['start']=f'{y}-01-01'
                vals.append(x)
            facts[t]={'units':{'USD':vals}}
        return {'cik':1,'facts':{'us-gaap':facts}}
    def test_proxy(self):
        r=measure(self.fixture(),'2026-12-07')['debt_equity_proxy']
        self.assertAlmostEqual(r['roic_proxy_tax21'],35/190*.79)
        self.assertAlmostEqual(r['incremental_roic_proxy_tax21'],15/60*.79)
        self.assertIsNone(r['wacc_spread'])
    def test_roce_separate(self):
        f=self.fixture();del f['facts']['us-gaap'][TAGS['current_debt']]
        r=measure(f,'2026-12-07')
        self.assertEqual(r['debt_equity_proxy']['status'],'NEEDS REVIEW')
        self.assertAlmostEqual(r['capital_employed']['roce'],35/200)
    def test_latest_missing(self):
        f=self.fixture();f['facts']['us-gaap'][TAGS['cash']]['units']['USD'].pop()
        self.assertEqual(measure(f,'2026-12-07')['debt_equity_proxy']['status'],'NEEDS REVIEW')
    def test_conflict(self):
        f=self.fixture(); a=f['facts']['us-gaap'][TAGS['cash']]['units']['USD'];a.append(dict(a[-1],val=20))
        self.assertEqual(measure(f,'2026-12-07')['debt_equity_proxy']['status'],'NEEDS REVIEW')
    def test_no_lookahead(self):
        r=measure(self.fixture(),'2026-03-01')['debt_equity_proxy']
        self.assertEqual(r['latest_fy'],'2024-12-31')
    def test_flat_capital(self):
        f=self.fixture()
        for x in f['facts']['us-gaap'][TAGS['assets']]['units']['USD']:x['val']=200
        self.assertIsNone(measure(f,'2026-12-07')['debt_equity_proxy']['incremental_roic_proxy_tax21'])
    def test_finance(self):
        f=self.fixture();f['cik']=37996
        self.assertEqual(measure(f,'2026-12-07')['status'],'SECTOR REVIEW')
    def test_mixed_vintage(self):
        f=self.fixture();f['facts']['us-gaap'][TAGS['cash']]['units']['USD'][-1]['accn']='different'
        self.assertEqual(measure(f,'2026-12-07')['debt_equity_proxy']['status'],'NEEDS REVIEW')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--asof',required=True);p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args();r=audit(Path(a.db).resolve(),a.asof)
    Path('sec_capital_proxy_audit.json').write_text(json.dumps(r,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in r.items() if k!='rows'},indent=2))
