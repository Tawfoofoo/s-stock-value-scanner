"""Research-only matched FCF vs FCF/share comparison.
Use three consecutive annual periods from the SAME latest observed 10-K vintage.
Weighted-average basic shares are a proxy; split comparability is not independently
verified. No alternative CapEx tags, fallback, valuation or trading eligibility.
"""
import json
import sqlite3
import unittest
from collections import defaultdict, Counter
from contextlib import closing
from datetime import date
from math import isfinite
from pathlib import Path
from research_sec_coverage_v2 import cash_pairs
from research_smart_fallback import annual_anchor

SHARES='WeightedAverageNumberOfSharesOutstandingBasic'


def measure(facts, asof):
    out={'cik':str(facts['cik']),'company':facts.get('entityName','')}
    def review(reason): return {**out,'status':'NEEDS REVIEW','reason':reason}
    latest,conflict=annual_anchor(facts,asof)
    if conflict or not latest: return review('missing or conflicting annual anchor')
    if (date.fromisoformat(asof)-date.fromisoformat(latest['fiscal_end'])).days>550:
        return review('stale annual anchor')
    key=(latest['available_on'],latest['source_id'])
    pairs=[r for r in cash_pairs(facts) if (r['available_on'],r['source_id'])==key]
    pairs.sort(key=lambda r:r['fiscal_end'],reverse=True)
    if len(pairs)<3 or pairs[0]['fiscal_end']!=latest['fiscal_end']:
        return review('missing latest same-filing FCF history')
    pairs=pairs[:3]
    if not all(330<=(date.fromisoformat(a['fiscal_end'])-date.fromisoformat(b['fiscal_end'])).days<=400 for a,b in zip(pairs,pairs[1:])):
        return review('nonconsecutive annual periods')
    groups=defaultdict(set)
    for x in facts['facts']['us-gaap'].get(SHARES,{}).get('units',{}).get('shares',[]):
        if (x.get('filed'),x.get('accn'))!=key or x.get('form') not in ('10-K','10-K/A'):
            continue
        v=x.get('val')
        if isinstance(v,(int,float)) and not isinstance(v,bool) and isfinite(v):
            groups[(x.get('start'),x.get('end'))].add(v)
    shares=[]
    for r in pairs:
        values=groups[(r['period_start'],r['fiscal_end'])]
        if len(values)!=1 or min(values)<=0: return review('missing or conflicting matched basic shares')
        shares.append(next(iter(values)))
    fcf=[r['ocf']-r['capex'] for r in pairs]
    per=[v/s for v,s in zip(fcf,shares)]
    def trend(values):
        return 10 if values[0]>=values[-1]>0 else 5 if values[0]>0 else 0
    def cagr(values):
        return (values[0]/values[-1])**.5-1 if min(values[0],values[-1])>0 else None
    total,per_cagr=cagr(fcf),cagr(per)
    return {**out,'status':'READY','filing':key[0],'accession':key[1],
            'periods':[r['fiscal_end'] for r in pairs],'fcf':fcf,'basic_weighted_shares':shares,
            'fcf_per_share':per,'fcf_cagr':total,'per_share_cagr':per_cagr,
            'shares_cagr':cagr(shares),'old_trend_points':trend(fcf),'new_trend_points':trend(per),
            'delta_trend_points':trend(per)-trend(fcf)}


def audit(path,asof):
    if not path.is_file(): raise FileNotFoundError('cache missing')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        rows=[measure(json.loads(p),asof) for (p,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik')]
    ready=[r for r in rows if r['status']=='READY']
    return {'asof':asof,'cached':len(rows),'ready':len(ready),
            'trend_point_changes':dict(Counter(r['delta_trend_points'] for r in ready)),
            'review_reasons':dict(Counter(r['reason'] for r in rows if r['status']!='READY')),
            'rows':rows,'note':'Three-year same-filing comparison only. Weighted-average shares; split comparability not independently verified. Not a returns backtest.'}


class ShareTests(unittest.TestCase):
    def fixture(self,fcf=(80,90,100),shares=(10,10,10)):
        def obs(values):
            return [dict(start=f'{y}-01-01',end=f'{y}-12-31',filed='2026-03-01',accn='a',form='10-K',val=v) for y,v in zip((2023,2024,2025),values)]
        return {'cik':1,'facts':{'us-gaap':{
            'NetCashProvidedByUsedInOperatingActivities':{'units':{'USD':obs([v+20 for v in fcf])}},
            'PaymentsToAcquirePropertyPlantAndEquipment':{'units':{'USD':obs([20]*3)}},
            SHARES:{'units':{'shares':obs(shares)}}}}}
    def test_same_shares(self):
        r=measure(self.fixture(),'2026-12-07')
        self.assertEqual(r['status'],'READY')
        self.assertEqual(r['delta_trend_points'],0)
        self.assertAlmostEqual(r['fcf_cagr'],r['per_share_cagr'])
    def test_dilution(self):
        r=measure(self.fixture(shares=(10,12,20)),'2026-12-07')
        self.assertEqual(r['delta_trend_points'],-5)
    def test_buybacks(self):
        r=measure(self.fixture(fcf=(100,90,80),shares=(10,8,6)),'2026-12-07')
        self.assertEqual(r['delta_trend_points'],5)
    def test_negative(self):
        r=measure(self.fixture(fcf=(-100,-80,-20)),'2026-12-07')
        self.assertIsNone(r['fcf_cagr']);self.assertIsNone(r['per_share_cagr'])
    def test_share_conflict(self):
        f=self.fixture();a=f['facts']['us-gaap'][SHARES]['units']['shares'];a.append(dict(a[-1],val=30))
        self.assertEqual(measure(f,'2026-12-07')['status'],'NEEDS REVIEW')
    def test_mixed_vintage(self):
        f=self.fixture();f['facts']['us-gaap'][SHARES]['units']['shares'][0]['accn']='other'
        self.assertEqual(measure(f,'2026-12-07')['status'],'NEEDS REVIEW')
    def test_no_lookahead(self):
        self.assertEqual(measure(self.fixture(),'2026-03-01')['status'],'NEEDS REVIEW')
    def test_stale(self):
        self.assertEqual(measure(self.fixture(),'2028-01-01')['status'],'NEEDS REVIEW')


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--asof',required=True);p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args();result=audit(Path(a.db).resolve(),a.asof)
    Path('sec_fcf_share_audit.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},indent=2))
    for r in result['rows']:
        if r['status']=='READY' and r['delta_trend_points']:
            print(r['company'],r['old_trend_points'],r['new_trend_points'],r['fcf_cagr'],r['per_share_cagr'])
