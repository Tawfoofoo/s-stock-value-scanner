"""PIT annual-score proxy ablation on frozen CDC events (research only).
Identical financial inputs for both scores; remove only four-year FCF bonus
and rescale remaining 90 points. NOT production V6 (annual ROE, explicit
debt tags, four-year series rather than vendor TTM/variable history).
No valuation gate. The frozen FCF/share-matched sample is itself selected.
"""
import argparse
import json
import os
import sqlite3
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from math import isfinite
from pathlib import Path
from research_quality import compare_quality
from research_event_review import validate, stats
from research_sec_benchmark import SAMPLE, resolve
from research_filing_refresh import SecClient

FLOW={'ocf':'NetCashProvidedByUsedInOperatingActivities',
      'capex':'PaymentsToAcquirePropertyPlantAndEquipment',
      'ni':'NetIncomeLoss'}
REV=('RevenueFromContractWithCustomerExcludingAssessedTax','SalesRevenueNet','Revenues')
BAL={'equity':'StockholdersEquity','current_debt':'DebtCurrent','long_debt':'LongTermDebtNoncurrent'}
EXCLUDED={'37996','1467858'}


def index_facts(facts):
    tags={**FLOW,**BAL,**{t:t for t in REV}}
    g=defaultdict(lambda:defaultdict(set))
    for field,tag in tags.items():
        for x in facts['facts']['us-gaap'].get(tag,{}).get('units',{}).get('USD',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                end,filed=date.fromisoformat(x['end']),date.fromisoformat(x['filed'])
                if filed<end: continue
                if field in BAL:
                    if x.get('start'): continue
                elif not 330<=(end-date.fromisoformat(x['start'])).days<=400: continue
                accn=x['accn']; v=x['val']
                if not isinstance(accn,str) or not accn or isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(v): continue
                g[(end,filed,accn)][field].add(v)
                if field not in BAL: g[(end,filed,accn)]['_starts'].add(x['start'])
            except (TypeError,ValueError,KeyError): continue
    return g


def score_at(g,asof):
    cutoff=date.fromisoformat(asof)
    visible=[k for k,v in g.items() if k[1]<cutoff and v['ocf']]
    years=sorted({k[0] for k in visible},reverse=True)[:4]
    if len(years)!=4 or (cutoff-years[0]).days>550 or any(not 330<=(a-b).days<=400 for a,b in zip(years,years[1:])):
        raise ValueError('four recent consecutive annual observations unavailable')
    keys=[]
    for fy in years:
        filed=max(k[1] for k in visible if k[0]==fy)
        matches=[k for k in visible if k[:2]==(fy,filed)]
        if len(matches)!=1: raise ValueError('ambiguous annual vintage')
        if len(g[matches[0]]['_starts'])>1: raise ValueError('conflicting annual period start')
        keys.append(matches[0])
    def unique(k,field):
        v=g[k][field]
        if len(v)!=1: raise ValueError('missing or conflicting '+field)
        return next(iter(v))
    valid=[t for t in REV if all(len(g[k][t])==1 and next(iter(g[k][t]))>0 for k in keys)]
    if not valid: raise ValueError('consistent annual revenue unavailable')
    if len({tuple(unique(k,t) for k in keys) for t in valid})>1:
        raise ValueError('conflicting revenue definitions')
    sales=[unique(k,valid[0]) for k in keys]
    ocf=[unique(k,'ocf') for k in keys]
    capex=[unique(k,'capex') for k in keys]
    earnings=[unique(k,'ni') for k in keys]
    equity=unique(keys[0],'equity')
    debt=[unique(keys[0],t) for t in ('current_debt','long_debt')]
    if equity<=0 or min(debt)<0 or min(capex)<0:
        raise ValueError('invalid equity/debt/capex')
    result=compare_quality(earnings[0]/equity,sum(debt)/equity,
                           [o-c for o,c in zip(ocf,capex)],sales,earnings,
                           ocf[0]/earnings[0] if earnings[0]>0 else None)
    return {**result,'latest_filing':keys[0][1].isoformat(),
            'provenance':[{'fiscal_end':k[0].isoformat(),'filed':k[1].isoformat(),'accession':k[2]} for k in keys]}


def evaluate(report,facts,mapping):
    validate(report)
    indexed={}; cached={}; rejected=Counter(); rows=[]
    for e in report['events']:
        ticker=e['ticker']; cik=str(mapping.get(ticker,''))
        if cik in EXCLUDED:
            rejected[e['period']+': captive finance review']+=1; continue
        if cik not in facts:
            rejected[e['period']+': no mapped facts']+=1; continue
        if cik not in indexed: indexed[cik]=index_facts(facts[cik])
        key=(cik,e['signal'])
        if key not in cached:
            try: cached[key]=score_at(indexed[cik],e['signal'])
            except ValueError as exc: cached[key]=str(exc)
        r=cached[key]
        if isinstance(r,str): rejected[e['period']+': '+r]+=1;continue
        rows.append({**e,'filing':r['latest_filing'],'baseline':r['baseline']>=70,
                     'candidate':r['candidate']>=70,'baseline_score':r['baseline'],
                     'candidate_score':r['candidate'],'bonus':r['fcf_bonus'],'provenance':r['provenance']})
    summary={}
    for period in ('development','holdout'):
        a=[r for r in rows if r['period']==period]
        summary[period]={'matched':len(a),'source_events':sum(e['period']==period for e in report['events']),
            'baseline':stats([r for r in a if r['baseline']]),
            'candidate':stats([r for r in a if r['candidate']]),
            'baseline_only':stats([r for r in a if r['baseline'] and not r['candidate']]),
            'candidate_only':stats([r for r in a if r['candidate'] and not r['baseline']])}
    return {'status':'EXPLORATORY' if rows else 'NO MATCHED INPUTS','summary':summary,
            'rejected':dict(rejected),'events':rows,
            'note':'Annual-score proxy, four-year history, frozen FCF/share matched sample, current ticker mapping, no valuation gate or portfolio returns. No production promotion.'}


class BonusTests(unittest.TestCase):
    def fixture(self):
        g=defaultdict(lambda:defaultdict(set))
        for i,y in enumerate(range(2022,2026)):
            k=(date(y,12,31),date(y+1,3,1),str(y))
            for field,v in {'ocf':100+i*10,'capex':20,'ni':50+i*5,REV[0]:200+i*20,
                            'equity':200,'current_debt':10,'long_debt':40}.items():
                g[k][field].add(v)
        return g
    def test_bonus(self):
        r=score_at(self.fixture(),'2026-12-07')
        self.assertEqual(r['fcf_bonus'],10);self.assertEqual(r['baseline'],100)
        self.assertEqual(r['candidate'],100)
    def test_no_lookahead(self):
        self.assertRaises(ValueError,score_at,self.fixture(),'2026-03-01')
    def test_missing_debt(self):
        g=self.fixture();g[max(g)]['current_debt'].clear()
        self.assertRaises(ValueError,score_at,g,'2026-12-07')
    def test_conflict(self):
        g=self.fixture();g[max(g)]['ocf'].add(999)
        self.assertRaises(ValueError,score_at,g,'2026-12-07')
    def test_loss_is_not_missing(self):
        g=self.fixture();g[max(g)]['ni']={-10}
        r=score_at(g,'2026-12-07');self.assertEqual(r['fcf_bonus'],10)
        self.assertLess(r['baseline'],100)
    def test_negative_fcf(self):
        g=self.fixture();g[max(g)]['capex']={200}
        self.assertEqual(score_at(g,'2026-12-07')['fcf_bonus'],0)
    def test_period_conflict(self):
        g=self.fixture();g[max(g)]['_starts']={'2025-01-01','2025-01-02'}
        self.assertRaises(ValueError,score_at,g,'2026-12-07')
    def test_index_vintage(self):
        f={'facts':{'us-gaap':{FLOW['ocf']:{'units':{'USD':[dict(form='10-K',start='2025-01-01',end='2025-12-31',filed='2026-03-01',accn='x',val=10)]}}}}}
        self.assertEqual(len(index_facts(f)),1)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('report');p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args()
    db=Path(a.db).resolve()
    if not db.is_file(): raise FileNotFoundError('research cache missing')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as conn:
        facts={str(f['cik']):f for (payload,) in conn.execute('SELECT payload FROM sec_facts_v1') for f in [json.loads(payload)]}
    mapping,_=resolve(SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT')).ticker_map(),SAMPLE)
    r=evaluate(json.loads(Path(a.report).read_text(encoding='utf-8')),facts,mapping)
    Path('sec_bonus_event_audit.json').write_text(json.dumps(r,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in r.items() if k!='events'},indent=2))
