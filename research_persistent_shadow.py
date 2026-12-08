"""Research-only two-process annual statement cache pilot.
SEC accession changes are invalidation hints, not evidence Yahoo has incorporated
a filing. No production writes, alerts, or qualification from this pilot.
Warm verification fetches fresh Yahoo annual statements independently and
compares with the cached candidate on identical fresh dynamic inputs.
Cache files remain on the temporary runner; no raw Yahoo data artifact.
"""
import argparse
import hashlib
import json
import os
import re
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

from research_shadow_replay import (SAMPLE, REFERENCE, STATEMENTS, canonical,
    pack, unpack, encode_frame, outcome, compare, load_engine, utc_now)
from research_filing_refresh import SecClient, latest_accessions
from research_fundamental_cache import FactsCache
from research_sec_benchmark import resolve

TTL=48*3600
SCHEMA='shadow-persistent-v1'


def filing_marker(cik,submissions):
    if FactsCache.key(cik)!=FactsCache.key(submissions['cik']):
        raise ValueError('CIK mismatch')
    acc=sorted(latest_accessions(cik,submissions))
    r=submissions['filings']['recent']
    cols=[r[k] for k in ('form','filingDate','accessionNumber','reportDate')]
    if len({len(c) for c in cols})!=1: raise ValueError('invalid filing metadata')
    annual=[]; current=[]
    for form,fd,a,rd in zip(*cols):
        if form=='10-K':
            if not a: raise ValueError('missing annual accession')
            annual.append((date.fromisoformat(fd),date.fromisoformat(rd),a))
        if form in ('8-K','8-K/A'):
            if not a: raise ValueError('missing current-report accession')
            current.append((date.fromisoformat(fd),a))
    if not annual: raise ValueError('annual report missing')
    newest=max(x[0] for x in annual)
    candidates=[x for x in annual if x[0]==newest]
    if len(set(candidates))!=1: raise ValueError('ambiguous annual report')
    _,fy,_=candidates[0]
    # Include latest current reports conservatively: not all 8-Ks contain earnings.
    current_ids=sorted({a for d,a in current if d==max(x[0] for x in current)}) if current else []
    return {'cik':FactsCache.key(cik),'accessions':acc,'annual_end':fy.isoformat(),
            'current_reports':current_ids}


def validate_annual(frames,marker,now):
    fy=date.fromisoformat(marker['annual_end'])
    if fy>=now.date(): raise ValueError('future annual fiscal end')
    for f in frames:
        encoded=encode_frame(f)
        dates=[datetime.fromisoformat(d).date() for d in encoded['dates']]
        if max(dates)!=fy or any(d>=now.date() for d in dates):
            raise ValueError('Yahoo annual period not aligned with SEC report')
        if not any(v is not None for row in encoded['values'] for v in row):
            raise ValueError('empty annual values')


def fingerprint(frames):
    return hashlib.sha256(canonical([encode_frame(f) for f in frames]).encode()).hexdigest()


class Store:
    def __init__(self,root,clock=utc_now):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.clock=clock
    def path(self,symbol):
        if not re.fullmatch(r'[A-Z0-9.-]{1,20}',symbol) or symbol in ('.','..'):
            raise ValueError('invalid ticker')
        return self.root/(symbol+'.json')
    def put(self,symbol,marker,frames):
        now=self.clock()
        validate_annual(frames,marker,now)
        payload={'schema':SCHEMA,'marker':marker,'bundle':json.loads(pack(symbol,frames,now))}
        raw=canonical({'payload':payload,'sha256':hashlib.sha256(canonical(payload).encode()).hexdigest()})
        with tempfile.NamedTemporaryFile(mode='w',dir=self.root,encoding='utf-8',delete=False) as f:
            f.write(raw);tmp=Path(f.name)
        try: os.replace(tmp,self.path(symbol))
        finally: tmp.unlink(missing_ok=True)
    def get(self,symbol,marker):
        raw=self.path(symbol).read_text(encoding='utf-8')
        envelope=json.loads(raw);p=envelope['payload']
        if hashlib.sha256(canonical(p).encode()).hexdigest()!=envelope['sha256']:
            raise ValueError('outer checksum mismatch')
        if p['schema']!=SCHEMA or p['marker']!=marker:
            raise ValueError('filing marker changed')
        captured=datetime.fromisoformat(p['bundle']['payload']['captured_at'])
        now=self.clock()
        if not 0<=(now-captured).total_seconds()<=TTL: raise ValueError('expired or future persistent cache')
        # The inner decoder verifies exact bundle identity and checksum. Its
        # one-hour replay clock is evaluated at original capture; actual age
        # was independently enforced above with the persistent policy.
        frames=unpack(canonical(p['bundle']),symbol,captured)
        validate_annual(frames,marker,now)
        return frames


def compare_outcomes(a,b):
    if a['status']!=b['status']: return ['evaluation_outcome']
    if a['status']=='REJECTED':
        return [] if a['reason']==b['reason'] else ['rejection_reason']
    d=compare(a['output'],b['output'])
    try: pd.testing.assert_frame_equal(a['indicators'],b['indicators'],check_exact=True)
    except AssertionError: d.append('indicator_frame')
    return d


def annual(ticker):
    return tuple(getattr(ticker,k) for k in STATEMENTS)


def pilot(phase,root,reference_dir):
    engine=load_engine(reference_dir/'engine.py')
    store=Store(root);client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
    mapping,missing=resolve(client.ticker_map(),tuple(SAMPLE))
    rows=[{'symbol':t,'status':'NEEDS REVIEW','reason':'ticker not mapped'} for t in missing]
    for symbol,cik in mapping.items():
        start=time.perf_counter()
        row={'symbol':symbol,'status':'NEEDS REVIEW','statement_fetches':0}
        try:
            marker=filing_marker(cik,client.get(cik,'submissions'))
            ticker=yf.Ticker(symbol)
            dynamic=(ticker.info,dict(ticker.fast_info))
            history=engine.history(symbol)
            if not dynamic[0] or not dynamic[1]: raise ValueError('dynamic data incomplete')
            if phase=='cold':
                t=time.perf_counter();fresh=annual(ticker);row['statement_fetches']+=1
                row['fresh_annual_seconds']=time.perf_counter()-t
                after=filing_marker(cik,client.get(cik,'submissions'))
                if after!=marker: raise ValueError('filing changed during capture')
                store.put(symbol,marker,fresh)
                cached=store.get(symbol,marker)
                row['cache_source']='NEW'
            else:
                t=time.perf_counter()
                try:
                    cached=store.get(symbol,marker)
                    row['cache_source']='HIT'
                except (OSError,ValueError,KeyError,TypeError):
                    row['cache_source']='INVALID OR MISSING'
                    raise ValueError('warm cache unavailable; no stale fallback')
                row['cache_read_seconds']=time.perf_counter()-t
                t=time.perf_counter();fresh=annual(ticker);row['statement_fetches']+=1
                row['fresh_annual_seconds']=time.perf_counter()-t
                after=filing_marker(cik,client.get(cik,'submissions'))
                if after!=marker: raise ValueError('filing changed during verification')
                validate_annual(fresh,marker,utc_now())
            identical=fingerprint(cached)==fingerprint(fresh)
            diff=compare_outcomes(outcome(engine,symbol,SAMPLE[symbol],(*dynamic,*fresh),history),
                                  outcome(engine,symbol,SAMPLE[symbol],(*dynamic,*cached),history))
            row.update(status='MATCH' if identical and not diff else 'MISMATCH',
                       statements_identical=identical,differences=diff)
            if not identical or diff:
                # Do not retain a known stale/mismatched candidate.
                store.path(symbol).unlink(missing_ok=True)
        except Exception as exc:
            row.update(error_type=type(exc).__name__)
            if isinstance(exc,ValueError) and str(exc) in ('filing changed during capture','filing changed during verification',
                'warm cache unavailable; no stale fallback','Yahoo annual period not aligned with SEC report',
                'dynamic data incomplete','empty annual values'):
                row['reason']=str(exc)
        row['elapsed_seconds']=time.perf_counter()-start
        rows.append(row)
        if client.blocked or 'ratelimit' in row.get('error_type','').lower(): break
        time.sleep(1)
    report={'phase':phase,'reference':REFERENCE,'requested':len(SAMPLE),'attempted':len(rows),
            'matched':sum(r['status']=='MATCH' for r in rows),
            'mismatched':sum(r['status']=='MISMATCH' for r in rows),
            'needs_review':sum(r['status']=='NEEDS REVIEW' for r in rows),
            'cache_hits':sum(r.get('cache_source')=='HIT' for r in rows),
            'sec_requests':client.requests,'rows':rows,
            'note':'Separate Python processes on one runner, not across days. Timings measure getter/read operations, not HTTP request counts or end-to-end live savings. Warm comparison deliberately downloads fresh annual data.'}
    Path('persistent_'+phase+'.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(report,indent=2,allow_nan=False))
    return 0 if report['matched']==len(SAMPLE) else 1


class PersistentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.now=datetime(2026,12,8,tzinfo=timezone.utc)
        self.store=Store(self.tmp.name,lambda:self.now)
        self.f=pd.DataFrame([[10,9]],index=['FCF'],columns=pd.to_datetime(['2025-12-31','2024-12-31']))
        self.marker={'cik':'0000000001','annual_end':'2025-12-31','accessions':['a'],'current_reports':[]}
    def put(self): self.store.put('A',self.marker,(self.f,self.f,self.f))
    def test_reopen_next_day(self):
        self.put();self.now+=timedelta(hours=25)
        s=Store(self.tmp.name,lambda:self.now)
        self.assertEqual(fingerprint(s.get('A',self.marker)),fingerprint((self.f,self.f,self.f)))
    def test_expired(self):
        self.put();self.now+=timedelta(hours=49)
        self.assertRaises(ValueError,self.store.get,'A',self.marker)
    def test_new_filing(self):
        self.put()
        self.assertRaises(ValueError,self.store.get,'A',{**self.marker,'accessions':['b']})
    def test_future_capture(self):
        self.put();self.now-=timedelta(seconds=1)
        self.assertRaises(ValueError,self.store.get,'A',self.marker)
    def test_missing(self): self.assertRaises(FileNotFoundError,self.store.get,'A',self.marker)
    def test_vendor_lag(self):
        self.assertRaises(ValueError,self.store.put,'A',{**self.marker,'annual_end':'2026-03-31'},(self.f,)*3)
    def test_empty(self):
        f=self.f.copy();f.iloc[:]=float('nan')
        self.assertRaises(ValueError,self.store.put,'A',self.marker,(f,)*3)
    def test_tamper(self):
        self.put();p=self.store.path('A');v=json.loads(p.read_text());v['payload']['marker']['annual_end']='2025-11-30';p.write_text(canonical(v))
        self.assertRaises(ValueError,self.store.get,'A',self.marker)
    def test_different_rejection(self):
        self.assertEqual(compare_outcomes({'status':'REJECTED','reason':'a'},{'status':'REJECTED','reason':'b'}),['rejection_reason'])
    def test_filing_marker(self):
        s={'cik':1,'filings':{'recent':{'form':['10-K','10-Q','8-K'],'filingDate':['2026-03-01','2026-05-01','2026-06-01'],'reportDate':['2025-12-31','2026-03-31','2026-06-01'],'accessionNumber':['a','b','c']}}}
        m=filing_marker(1,s)
        self.assertEqual(m['annual_end'],'2025-12-31');self.assertEqual(m['accessions'],['a','b']);self.assertEqual(m['current_reports'],['c'])


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['cold','warm']);p.add_argument('--root',type=Path,required=True);p.add_argument('--reference-dir',type=Path,required=True)
    a=p.parse_args();raise SystemExit(pilot(a.phase,a.root,a.reference_dir))
