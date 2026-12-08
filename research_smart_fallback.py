"""Research-only FCF snapshot freshness and bounded display fallback.
The offline audit uses annual OCF observations as its latest-period anchor,
not a live confirmation of the latest filing. No trade/qualification output.
"""
import json
import sqlite3
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from math import isfinite
from pathlib import Path


def classify(asof, snapshot, latest, conflict=False, max_age=550):
    """snapshot and latest contain fiscal_end, available_on and source_id.
    A previous verified snapshot is display-only; never qualifies a new entry.
    """
    def review(reason):
        return {'status':'NEEDS REVIEW','reason':reason,'display_allowed':False,'new_entry_allowed':False}
    if conflict or not latest or not snapshot:
        return review('conflict or missing verified observation')
    try:
        cutoff=date.fromisoformat(asof)
        s, sf=(date.fromisoformat(snapshot[k]) for k in ('fiscal_end','available_on'))
        l, lf=(date.fromisoformat(latest[k]) for k in ('fiscal_end','available_on'))
        if not snapshot.get('source_id') or not latest.get('source_id') or not s<=sf<cutoff or not l<=lf<cutoff or s>l or sf>lf:
            return review('invalid snapshot chronology or provenance')
        age=(cutoff-s).days
        gap=(l-s).days
        if age>max_age or (gap!=0 and not 330<=gap<=400):
            return review('snapshot too old or more than one fiscal period behind')
        same=(s==l and sf==lf and snapshot['source_id']==latest['source_id'])
        if s==l and sf==lf and not same:
            return review('ambiguous same-day filing vintage')
        return {'status':'CURRENT OBSERVATION' if same else 'FALLBACK',
                'display_allowed':True,'new_entry_allowed':False,'age_days':age,
                'snapshot_fy':s.isoformat(),'latest_observed_fy':l.isoformat(),
                'snapshot_source':snapshot['source_id'],'latest_source':latest['source_id']}
    except (ValueError,KeyError,TypeError):
        return review('invalid dates or fields')


def annual_anchor(facts,asof):
    """Inspect the newest visible annual OCF vintage and exact PPE conflicts.
    Missing PPE is not a conflict; multiple distinct values or negative PPE are.
    """
    from research_sec_coverage_v2 import OCF, PPE
    cutoff=date.fromisoformat(asof)
    gaap=facts['facts']['us-gaap']
    groups=defaultdict(lambda:defaultdict(set))
    for field,tag in (('ocf',OCF),('capex',PPE)):
        for x in gaap.get(tag,{}).get('units',{}).get('USD',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                start,end,filed=(date.fromisoformat(x[k]) for k in ('start','end','filed'))
                accn=x['accn']; v=x['val']
                if not 330<=(end-start).days<=400 or not end<=filed<cutoff or not isinstance(accn,str) or not accn: continue
                if isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(v): continue
                groups[(end,filed,accn,start)][field].add(v)
            except (ValueError,KeyError,TypeError):
                continue
    observed=[k for k,g in groups.items() if g['ocf']]
    if not observed: return None,False
    end,filed=max((k[0],k[1]) for k in observed)
    matches=[k for k in observed if k[:2]==(end,filed)]
    if len(matches)!=1: return None,True
    key=matches[0]; g=groups[key]
    conflict=len(g['ocf'])!=1 or len(g['capex'])>1 or any(v<0 for v in g['capex'])
    return dict(fiscal_end=end.isoformat(),available_on=filed.isoformat(),source_id=key[2]),conflict


def evaluate(facts,asof):
    from research_sec_coverage_v2 import cash_pairs,status
    latest,conflict=annual_anchor(facts,asof)
    measured=status(cash_pairs(facts),str(facts['cik']),asof)
    prior=measured.get('provenance',[None])[0]
    out=classify(asof,prior,latest,conflict)
    if out['display_allowed']:
        out['fcf']=measured['fcf']; out['years']=measured['years']
    return {'cik':str(facts['cik']),'company':facts.get('entityName',''),**out}


def audit(path,asof):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        rows=[evaluate(json.loads(p),asof) for (p,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik')]
    return {'asof':asof,'cached':len(rows),'counts':dict(Counter(r['status'] for r in rows)),
            'rows':rows,'note':'Offline annual OCF observation anchor only; no qualification. No unapproved CapEx substitutions.'}


class FallbackTests(unittest.TestCase):
    def row(self,y=2025,filing=None,source='a'):
        return dict(fiscal_end=f'{y}-12-31',available_on=filing or f'{y+1}-03-01',source_id=source)
    def test_current(self):
        r=classify('2026-06-01',self.row(),self.row())
        self.assertEqual(r['status'],'CURRENT OBSERVATION'); self.assertFalse(r['new_entry_allowed'])
    def test_prior_year(self):
        r=classify('2026-04-01',self.row(2024),self.row())
        self.assertEqual(r['status'],'FALLBACK'); self.assertTrue(r['display_allowed']); self.assertFalse(r['new_entry_allowed'])
    def test_prior_vintage(self):
        r=classify('2026-05-01',self.row(),self.row(filing='2026-04-01',source='b'))
        self.assertEqual(r['status'],'FALLBACK')
    def test_too_old(self):
        self.assertEqual(classify('2026-12-07',self.row(2024),self.row())['status'],'NEEDS REVIEW')
    def test_two_year_gap(self):
        self.assertEqual(classify('2026-04-01',self.row(2023),self.row(),max_age=1000)['status'],'NEEDS REVIEW')
    def test_future(self):
        self.assertEqual(classify('2026-03-01',self.row(),self.row())['status'],'NEEDS REVIEW')
    def test_conflict(self):
        self.assertEqual(classify('2026-06-01',self.row(2024),self.row(),True)['status'],'NEEDS REVIEW')
    def test_no_anchor(self):
        self.assertFalse(classify('2026-06-01',self.row(),None)['display_allowed'])
    def test_same_day_ambiguity(self):
        self.assertEqual(classify('2026-06-01',self.row(),self.row(source='b'))['status'],'NEEDS REVIEW')
    def test_missing_provenance(self):
        self.assertEqual(classify('2026-06-01',self.row(source=''),self.row())['status'],'NEEDS REVIEW')


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--asof',required=True); p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args(); result=audit(Path(a.db).resolve(),a.asof)
    Path('sec_fallback_audit.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},indent=2))
    for r in result['rows']:
        if r['status']=='FALLBACK': print(r['company'],r['snapshot_fy'],r['latest_observed_fy'],r['age_days'])
