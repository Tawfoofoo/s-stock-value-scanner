"""Research-only FCF coverage ablation. Same-vintage cash-flow pair.
Do not substitute broader capital expenditure tags into the standard PPE metric.
A candidate tag is separately reported for subsequent manual taxonomy review.
"""
import json
import sqlite3
import unittest
from collections import defaultdict
from contextlib import closing
from datetime import date
from math import isfinite
from pathlib import Path
from research_history import pit_annual
from research_sec_pilot import extract_cashflow

OCF='NetCashProvidedByUsedInOperatingActivities'
PPE='PaymentsToAcquirePropertyPlantAndEquipment'
ALT=('PaymentsToAcquireProductiveAssets',
     'PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets',
     'PaymentsToAcquirePropertyPlantAndEquipmentGross',
     'PaymentsToAcquireFixedAssets')


def cash_pairs(facts, tag=PPE):
    ticker=str(facts['cik'])
    gaap=facts['facts']['us-gaap']
    groups=defaultdict(lambda:defaultdict(set))
    for field, name in (('ocf',OCF),('capex',tag)):
        for x in gaap.get(name,{}).get('units',{}).get('USD',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                start,end,filed=(date.fromisoformat(x[k]) for k in ('start','end','filed'))
                if not 330<=(end-start).days<=400 or filed<end: continue
                value=x['val']; accn=x['accn']
                if not isinstance(accn,str) or not accn.strip(): continue
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(value): continue
                groups[(start,end,filed,accn)][field].add(value)
            except (ValueError,TypeError,KeyError):
                continue
    rows=[]
    for (start,end,filed,accn),g in sorted(groups.items()):
        if len(g['ocf'])!=1 or len(g['capex'])!=1: continue
        ocf=next(iter(g['ocf'])); capex=next(iter(g['capex']))
        if capex<0: continue
        rows.append(dict(ticker=ticker,fiscal_end=end.isoformat(),available_on=filed.isoformat(),
                         source_id=accn,period_start=start.isoformat(),ocf=ocf,capex=capex,capex_tag=tag))
    return rows


def status(rows,ticker,asof):
    try:
        chosen=pit_annual(rows,ticker,asof,count=4,minimum=3)
        return {'status':'READY','years':len(chosen),'latest_fy':chosen[0]['fiscal_end'],
                'fcf':[r['ocf']-r['capex'] for r in chosen],
                'provenance':[{k:r[k] for k in ('fiscal_end','available_on','source_id')} for r in chosen]}
    except ValueError as exc:
        return {'status':'NEEDS REVIEW','reason':str(exc)}


def evaluate(facts,asof):
    ticker=str(facts['cik'])
    original,_=extract_cashflow(facts,ticker)
    pair=status(cash_pairs(facts),ticker,asof)
    old=status(original,ticker,asof)
    options={}
    if pair['status']!='READY':
        for tag in ALT:
            result=status(cash_pairs(facts,tag),ticker,asof)
            if result['status']=='READY': options[tag]=result
    return {'cik':ticker,'company':facts.get('entityName',''),'original':old,'exact_pair':pair,
            'alternative_candidates_not_approved':options}


def audit(path,asof):
    if not path.is_file(): raise FileNotFoundError('cache missing')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        rows=[evaluate(json.loads(p),asof) for (p,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik')]
    old=sum(r['original']['status']=='READY' for r in rows)
    pair=sum(r['exact_pair']['status']=='READY' for r in rows)
    alt=sum(bool(r['alternative_candidates_not_approved']) for r in rows)
    return dict(asof=asof,cached=len(rows),original_ready=old,exact_pair_ready=pair,
                alternative_candidates=alt,rows=rows,
                note='Exact-pair coverage is FCF only, not complete Quality Score; alternative tags are not approved.')


class CoverageTests(unittest.TestCase):
    def fixture(self):
        def obs(val):
            return [dict(start=f'{y}-01-01',end=f'{y}-12-31',filed=f'{y+1}-03-01',accn=str(y),form='10-K',val=val) for y in range(2022,2026)]
        return {'cik':1,'facts':{'us-gaap':{OCF:{'units':{'USD':obs(100)}},PPE:{'units':{'USD':obs(20)}}}}}
    def test_no_income_required(self):
        r=evaluate(self.fixture(),'2026-12-07')
        self.assertEqual(r['exact_pair']['fcf'],[80]*4)
        self.assertNotEqual(r['original']['status'],'READY')
    def test_vintage(self):
        f=self.fixture(); f['facts']['us-gaap'][PPE]['units']['USD'][-1]['accn']='other'
        self.assertEqual(len(cash_pairs(f)),3)
    def test_conflict(self):
        f=self.fixture(); a=f['facts']['us-gaap'][PPE]['units']['USD']; a.append(dict(a[-1],val=30))
        self.assertEqual(len(cash_pairs(f)),3)
    def test_future(self):
        r=status(cash_pairs(self.fixture()),'1','2026-03-01')
        self.assertEqual(r['latest_fy'],'2024-12-31')
    def test_alternative_separate(self):
        f=self.fixture(); g=f['facts']['us-gaap']; g[ALT[0]]=g.pop(PPE)
        r=evaluate(f,'2026-12-07')
        self.assertNotEqual(r['exact_pair']['status'],'READY')
        self.assertIn(ALT[0],r['alternative_candidates_not_approved'])
    def test_negative_capex_rejected(self):
        f=self.fixture(); f['facts']['us-gaap'][PPE]['units']['USD'][-1]['val']=-20
        self.assertEqual(len(cash_pairs(f)),3)


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--asof',required=True); p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args(); result=audit(Path(a.db).resolve(),a.asof)
    Path('sec_coverage_v2.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},indent=2))
    for r in result['rows']:
        if r['original']['status']!='READY':
            print(r['company'],r['exact_pair']['status'],list(r['alternative_candidates_not_approved']))
