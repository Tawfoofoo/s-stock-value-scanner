"""Diagnose SEC/Yahoo fiscal period label differences without relaxing cache gates.
Compare three independent annual anchors from the latest original 10-K:
operating cash flow, total assets, net income. No alias is approved by this
diagnostic; exact-period policy and production remain unchanged.
"""
import argparse
import json
import math
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yfinance as yf
import pandas as pd
from research_persistent_shadow import filing_marker, annual, STATEMENTS
from research_shadow_replay import encode_frame
from research_filing_refresh import SecClient
from research_fundamental_cache import FactsCache
from research_sec_benchmark import resolve

SAMPLE=('AAPL','HD','INTC')
ANCHORS=(
 ('cashflow','Operating Cash Flow','NetCashProvidedByUsedInOperatingActivities',True),
 ('balance_sheet','Total Assets','Assets',False),
 ('income_stmt','Net Income','NetIncomeLoss',True),
)


def original_annual(cik,submissions):
    marker=filing_marker(cik,submissions)
    r=submissions['filings']['recent']
    matches=[(fd,a) for form,fd,a,rd in zip(r['form'],r['filingDate'],r['accessionNumber'],r['reportDate'])
             if form=='10-K' and rd==marker['annual_end']]
    if not matches: raise ValueError('annual accession missing')
    fd=max(x[0] for x in matches)
    acc={a for d,a in matches if d==fd}
    if len(acc)!=1: raise ValueError('ambiguous annual accession')
    return marker,fd,next(iter(acc))


def sec_value(facts,tag,fy,fd,acc,flow):
    values=set()
    for x in facts['facts']['us-gaap'].get(tag,{}).get('units',{}).get('USD',[]):
        try:
            if x.get('form')!='10-K' or (x.get('end'),x.get('filed'),x.get('accn'))!=(fy,fd,acc): continue
            if flow:
                if not 330<=(date.fromisoformat(fy)-date.fromisoformat(x['start'])).days<=400: continue
            elif x.get('start'): continue
            v=x['val']
            if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v): values.add(v)
        except (KeyError,TypeError,ValueError): continue
    return next(iter(values)) if len(values)==1 else None


def inspect_frame(frame,label):
    f=encode_frame(frame)
    dates=[datetime.fromisoformat(d).date() for d in f['dates']]
    populated=[i for i in range(len(dates)) if any(row[i] is not None for row in f['values'])]
    if not populated: raise ValueError('no populated annual columns')
    i=max(populated,key=lambda i:dates[i])
    values={row[i] for name,row in zip(f['rows'],f['values']) if name==label and row[i] is not None}
    return {'latest_column':max(dates).isoformat(),'latest_populated_column':dates[i].isoformat(),
            'value':next(iter(values)) if len(values)==1 else None}


def diagnose(cik,submissions,facts,frames):
    marker,fd,acc=original_annual(cik,submissions)
    if FactsCache.key(facts['cik'])!=marker['cik']: raise ValueError('company facts identity mismatch')
    fy=marker['annual_end']; end=date.fromisoformat(fy)
    details=[]
    for frame,(name,label,tag,flow) in zip(frames,ANCHORS):
        observed=inspect_frame(frame,label)
        v=sec_value(facts,tag,fy,fd,acc,flow)
        y=observed.pop('value')
        # Allow no numerical drift other than floating representation.
        equal=v is not None and y is not None and math.isclose(y,v,rel_tol=1e-12,abs_tol=.01)
        delta=(date.fromisoformat(observed['latest_populated_column'])-end).days
        details.append({'statement':name,**observed,'days_from_sec':delta,
                        'sec_anchor_available':v is not None,'yahoo_anchor_available':y is not None,
                        'anchor_matches':equal})
    if all(r['anchor_matches'] and abs(r['days_from_sec'])<=7 for r in details):
        status='DATE LABEL CANDIDATE' if any(r['days_from_sec'] for r in details) else 'EXACT POPULATED PERIOD'
    else: status='NEEDS REVIEW'
    return {'sec_fiscal_end':fy,'filing_date':fd,'accession':acc,'status':status,
            'statements':details,'cache_alias_approved':False}


def main():
    client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
    mapping,missing=resolve(client.ticker_map(),SAMPLE)
    rows=[{'symbol':t,'status':'NEEDS REVIEW','reason':'unmapped'} for t in missing]
    for symbol,cik in mapping.items():
        try:
            s=client.get(cik,'submissions')
            f=client.get(cik,'facts')
            frames=annual(yf.Ticker(symbol))
            after=client.get(cik,'submissions')
            if filing_marker(cik,s)!=filing_marker(cik,after): raise ValueError('filing changed during diagnosis')
            rows.append({'symbol':symbol,**diagnose(cik,s,f,frames)})
        except Exception as exc:
            rows.append({'symbol':symbol,'status':'NEEDS REVIEW','error_type':type(exc).__name__})
        if client.blocked: break
    report={'requested':len(SAMPLE),'attempted':len(rows),'rows':rows,'sec_requests':client.requests,
            'note':'Diagnostic only: three latest annual anchors, no approval to align dates or reuse cache.'}
    Path('period_alignment_report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
    return 0 if len(rows)==len(SAMPLE) and all('statements' in r for r in rows) else 1


class AlignmentTests(unittest.TestCase):
    def fixture(self,shift=3):
        fy='2025-09-27';fd='2025-10-31';acc='x'
        s={'cik':1,'filings':{'recent':{'form':['10-K'],'filingDate':[fd],'reportDate':[fy],'accessionNumber':[acc]}}}
        gaap={};frames=[]
        for i,(_,label,tag,flow) in enumerate(ANCHORS):
            x=dict(form='10-K',end=fy,filed=fd,accn=acc,val=(i+1)*100)
            if flow:x['start']='2024-09-29'
            gaap[tag]={'units':{'USD':[x]}}
            frames.append(pd.DataFrame([[(i+1)*100]],index=[label],columns=[pd.Timestamp(fy)+pd.Timedelta(days=shift)]))
        return s,{'cik':1,'facts':{'us-gaap':gaap}},frames
    def test_candidate(self):
        s,f,d=self.fixture();r=diagnose(1,s,f,d)
        self.assertEqual(r['status'],'DATE LABEL CANDIDATE');self.assertFalse(r['cache_alias_approved'])
    def test_stale_period(self):
        s,f,d=self.fixture(-365)
        self.assertEqual(diagnose(1,s,f,d)['status'],'NEEDS REVIEW')
    def test_amount_mismatch(self):
        s,f,d=self.fixture();d[0].iloc[0,0]=999
        self.assertEqual(diagnose(1,s,f,d)['status'],'NEEDS REVIEW')
    def test_exact(self):
        s,f,d=self.fixture(0)
        self.assertEqual(diagnose(1,s,f,d)['status'],'EXACT POPULATED PERIOD')
    def test_empty_future_column(self):
        s,f,d=self.fixture(0);d[0][pd.Timestamp('2026-09-30')]=float('nan')
        r=diagnose(1,s,f,d)
        self.assertEqual(r['statements'][0]['latest_populated_column'],'2025-09-27')
        self.assertEqual(r['statements'][0]['latest_column'],'2026-09-30')
    def test_wrong_accession(self):
        s,f,d=self.fixture();f['facts']['us-gaap'][ANCHORS[0][2]]['units']['USD'][0]['accn']='y'
        self.assertEqual(diagnose(1,s,f,d)['status'],'NEEDS REVIEW')


if __name__=='__main__': raise SystemExit(main())
