"""Offline Fundamental Growth Composite data coverage pilot.
Same revenue definition across six fiscal years; no derived gross profit,
no imputed R&D amounts. Missing R&D tag is a research-only neutral z-score
scenario, not proof that the company has no R&D expense. No production score.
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
from research_growth import composite

REVENUE=('RevenueFromContractWithCustomerExcludingAssessedTax','SalesRevenueNet','Revenues')
GP='GrossProfit'
RD='ResearchAndDevelopmentExpense'
EXCLUDED={'37996','1467858'}


def groups(facts,asof):
    cutoff=date.fromisoformat(asof)
    out=defaultdict(lambda:defaultdict(set))
    for tag in (*REVENUE,GP,RD):
        for x in facts['facts']['us-gaap'].get(tag,{}).get('units',{}).get('USD',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                start,end,filed=(date.fromisoformat(x[k]) for k in ('start','end','filed'))
                accn=x['accn']; v=x['val']
                if not 330<=(end-start).days<=400 or not end<=filed<cutoff: continue
                if not isinstance(accn,str) or not accn or isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(v): continue
                out[(end,filed,accn,start)][tag].add(v)
            except (KeyError,TypeError,ValueError): continue
    return out


def extract(facts,asof):
    if str(facts['cik']) in EXCLUDED: raise ValueError('captive finance sector review')
    g=groups(facts,asof)
    anchors=[k for k,v in g.items() if any(v[t] for t in REVENUE)]
    if not anchors: raise ValueError('no annual revenue observations')
    latest=max(k[0] for k in anchors)
    if (date.fromisoformat(asof)-latest).days>550: raise ValueError('stale annual revenue')
    # Latest observed revenue filing per fiscal year, not newest complete pair.
    dates=sorted({k[0] for k in anchors},reverse=True)[:6]
    if len(dates)!=6 or any(not 330<=(a-b).days<=400 for a,b in zip(dates,dates[1:])):
        raise ValueError('six consecutive revenue periods required')
    chosen=[]
    for fy in dates:
        filed=max(k[1] for k in anchors if k[0]==fy)
        keys=[k for k in anchors if k[:2]==(fy,filed)]
        if len(keys)!=1: raise ValueError('ambiguous latest revenue vintage')
        chosen.append(keys[0])
    valid=[t for t in REVENUE if all(len(g[k][t])==1 and next(iter(g[k][t]))>0 for k in chosen)]
    if not valid: raise ValueError('no consistent six-year revenue tag')
    # If multiple definitions are present and disagree, do not pick one.
    values={tuple(next(iter(g[k][t])) for k in chosen) for t in valid}
    if len(values)!=1: raise ValueError('conflicting revenue definitions')
    tag=valid[0]
    rows=[]
    rd_present=[]
    for k in chosen:
        end,filed,accn,start=k; v=g[k]
        if len(v[GP])!=1: raise ValueError('missing or conflicting gross profit')
        if len(v[RD])>1 or any(x<0 for x in v[RD]): raise ValueError('invalid R&D observation')
        rd=next(iter(v[RD])) if v[RD] else None
        rd_present.append(rd is not None)
        rows.append({'fiscal_end':end.isoformat(),'available_on':filed.isoformat(),'source_id':accn,
                     'sales':next(iter(v[tag])),'gross_profit':next(iter(v[GP])),'rd':rd})
    if any(rd_present) and not all(rd_present): raise ValueError('partial six-year R&D coverage')
    if not any(rd_present):
        # Other vintages with R&D within selected periods mean missing, not unreported.
        if any(v[RD] for k,v in g.items() if k[0] in dates):
            raise ValueError('R&D present in unmatched vintage')
    return rows,tag,all(rd_present)


def audit(path,asof):
    if not path.is_file(): raise FileNotFoundError('cache missing')
    universe={}; metadata={}; rejected={}
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        for (payload,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik'):
            f=json.loads(payload); cik=str(f['cik'])
            try:
                rows,tag,rd=extract(f,asof)
                universe[cik]=rows
                metadata[cik]={'company':f.get('entityName',''),'revenue_tag':tag,'rd_complete':rd,'rows':rows}
            except ValueError as exc: rejected[cik]={'company':f.get('entityName',''),'reason':str(exc)}
    strict={k:v for k,v in universe.items() if metadata[k]['rd_complete']}
    # Minimum count remains three from the research model; no trading interpretation.
    a=composite(strict,asof); b=composite(universe,asof)
    return {'asof':asof,'cached':len(universe)+len(rejected),'matched_six_years':len(universe),
            'rd_complete':len(strict),'rd_neutral_candidate':len(universe)-len(strict),
            'strict_status':a['status'],'neutral_scenario_status':b['status'],
            'reasons':dict(Counter(v['reason'] for v in rejected.values())),
            'strict_scores':a['scores'],'neutral_scenario_scores':b['scores'],
            'metadata':metadata,'rejected':rejected,
            'note':'Convenience sample, not full-market percentile or return backtest. Neutral R&D is exploratory only.'}


class GrowthAdapterTests(unittest.TestCase):
    def fixture(self,rd=True):
        def obs(vals):
            return [dict(start=f'{y}-01-01',end=f'{y}-12-31',filed=f'{y+1}-03-01',accn=str(y),form='10-K',val=v) for y,v in zip(range(2020,2026),vals)]
        tags={REVENUE[0]:{'units':{'USD':obs([100,110,120,130,140,150])}},
              GP:{'units':{'USD':obs([40,44,48,52,56,60])}}}
        if rd: tags[RD]={'units':{'USD':obs([5,6,7,8,9,10])}}
        return {'cik':1,'facts':{'us-gaap':tags}}
    def test_full(self):
        rows,tag,rd=extract(self.fixture(),'2026-12-07')
        self.assertEqual(len(rows),6);self.assertEqual(tag,REVENUE[0]);self.assertTrue(rd)
    def test_missing_rd(self):
        rows,_,rd=extract(self.fixture(False),'2026-12-07')
        self.assertFalse(rd);self.assertIsNone(rows[0]['rd'])
    def test_partial_rd(self):
        f=self.fixture();f['facts']['us-gaap'][RD]['units']['USD'].pop()
        self.assertRaises(ValueError,extract,f,'2026-12-07')
    def test_future(self):
        self.assertRaises(ValueError,extract,self.fixture(),'2026-03-01')
    def test_gap(self):
        f=self.fixture();f['facts']['us-gaap'][REVENUE[0]]['units']['USD'].pop(2)
        self.assertRaises(ValueError,extract,f,'2026-12-07')
    def test_no_gross_profit(self):
        f=self.fixture();del f['facts']['us-gaap'][GP]
        self.assertRaises(ValueError,extract,f,'2026-12-07')
    def test_conflicting_definitions(self):
        f=self.fixture();g=f['facts']['us-gaap']
        g[REVENUE[1]]=json.loads(json.dumps(g[REVENUE[0]]));g[REVENUE[1]]['units']['USD'][-1]['val']=200
        self.assertRaises(ValueError,extract,f,'2026-12-07')
    def test_new_incomplete_vintage(self):
        f=self.fixture();a=f['facts']['us-gaap'][REVENUE[0]]['units']['USD']
        a.append(dict(a[-1],filed='2026-04-01',accn='amend'))
        self.assertRaises(ValueError,extract,f,'2026-12-07')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--asof',required=True);p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args();r=audit(Path(a.db).resolve(),a.asof)
    Path('sec_growth_audit.json').write_text(json.dumps(r,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in r.items() if k not in ('metadata','rejected','strict_scores','neutral_scenario_scores')},indent=2))
