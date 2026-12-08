"""Research-only end-to-end timing of direct vs hybrid warm paths.
Separate processes and a seeded cache. Warm path really skips annual statement
getters on valid hits; SEC lookup/check time is included. Fresh dynamic inputs
are fetched in both paths. No production data, decisions, alerts, or raw
provider statements are published. A single sequential trial is not a speed
guarantee; vendor response and dynamic inputs can differ between passes.
"""
import argparse
import hashlib
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import pandas as pd
import yfinance as yf
from research_shadow_replay import SAMPLE, REFERENCE, canonical, outcome, load_engine, compare
from research_persistent_shadow import filing_marker, annual, fingerprint
from research_hybrid_shadow import HybridStore
from research_filing_refresh import SecClient
from research_sec_benchmark import resolve

DYNAMIC_INFO=('shortName','currentPrice','sharesOutstanding','marketCap','totalCash','totalDebt','returnOnEquity','debtToEquity')
DYNAMIC_FAST=('lastPrice','shares','marketCap')


def digest_inputs(dynamic,history):
    def values(d,keys):
        return {k:None if d.get(k) is None else str(d[k]) for k in keys}
    h=hashlib.sha256()
    h.update(canonical([values(dynamic[0],DYNAMIC_INFO),values(dynamic[1],DYNAMIC_FAST)]).encode())
    h.update(history.to_json(date_format='iso',double_precision=15).encode())
    return h.hexdigest()


def select_frames(store,symbol,marker,loader):
    if marker is not None:
        try:
            frames,kind=store.get(symbol,marker)
            return frames,'CACHE HIT',kind,0
        except (OSError,ValueError,TypeError,KeyError):
            pass
    return loader(),'LIVE FALLBACK','unavailable or invalid cache',1


def timed(mode,root,reference_dir):
    engine=load_engine(reference_dir/'engine.py')
    store=HybridStore(root)
    rows=[];client=None;mapping={}
    started=time.perf_counter()
    if mode=='hybrid':
        try:
            client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
            mapping,_=resolve(client.ticker_map(),tuple(SAMPLE))
        except Exception: pass
    mapping_seconds=time.perf_counter()-started
    for symbol,sector in SAMPLE.items():
        start=time.perf_counter();row={'symbol':symbol,'status':'NEEDS REVIEW','annual_bundle_calls':0}
        try:
            ticker=yf.Ticker(symbol)
            dynamic=(ticker.info,dict(ticker.fast_info))
            history=engine.history(symbol)
            if not dynamic[0] or not dynamic[1]: raise ValueError('dynamic data incomplete')
            marker=None
            if mode=='hybrid' and client is not None and not client.blocked and symbol in mapping:
                t=time.perf_counter()
                try: marker=filing_marker(mapping[symbol],client.get(mapping[symbol],'submissions'))
                except Exception: pass
                row['filing_check_seconds']=time.perf_counter()-t
            def fetch():
                row['annual_bundle_calls']+=1
                return annual(ticker)
            t=time.perf_counter()
            if mode=='direct':
                frames=fetch();source='DIRECT';reason='fresh provider data'
            else:
                frames,source,reason,_=select_frames(store,symbol,marker,fetch)
            row['annual_selection_seconds']=time.perf_counter()-t
            row.update(source=source,reason=reason,annual_fingerprint=fingerprint(frames),
                       dynamic_fingerprint=digest_inputs(dynamic,history))
            r=outcome(engine,symbol,sector,(*dynamic,*frames),history)
            row['status']=r['status']
            if r['status']=='OK':
                # Evaluator results contain public derived data only; no provider
                # statements, dynamic inputs or history are written to reports.
                row['output']=r['output']
            else: row['rejection_reason']=r['reason']
        except Exception as exc:
            row['status']='NEEDS REVIEW';row['error_type']=type(exc).__name__
        row['elapsed_seconds']=time.perf_counter()-start;rows.append(row)
        if 'ratelimit' in row.get('error_type','').lower(): break
        time.sleep(.5)
    report={'mode':mode,'reference':REFERENCE,'requested':len(SAMPLE),'attempted':len(rows),
            'wall_seconds':time.perf_counter()-started,'mapping_seconds':mapping_seconds,
            'annual_bundle_calls':sum(r['annual_bundle_calls'] for r in rows),
            'cache_hits':sum(r.get('source')=='CACHE HIT' for r in rows),
            'needs_review':sum(r['status']=='NEEDS REVIEW' for r in rows),
            'sec_requests':client.requests if client else {},'rows':rows}
    def default(x):
        if hasattr(x,'item'): return x.item()
        raise TypeError(type(x).__name__)
    Path('speed_'+mode+'.json').write_text(json.dumps(report,indent=2,allow_nan=False,default=default),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))
    return 0 if len(rows)==len(SAMPLE) and report['needs_review']==0 else 1


def review(direct,hybrid):
    if direct['reference']!=REFERENCE or hybrid['reference']!=REFERENCE:
        raise ValueError('reference mismatch')
    if direct['mode']!='direct' or hybrid['mode']!='hybrid':
        raise ValueError('mode mismatch')
    a={r['symbol']:r for r in direct['rows']};b={r['symbol']:r for r in hybrid['rows']}
    if len(a)!=len(direct['rows']) or len(b)!=len(hybrid['rows']): raise ValueError('duplicate result')
    rows=[]
    for symbol in SAMPLE:
        x,y=a.get(symbol),b.get(symbol)
        r={'symbol':symbol,'status':'NEEDS REVIEW'}
        if x and y and x['status'] in ('OK','REJECTED') and y['status'] in ('OK','REJECTED'):
            annual_same=x['annual_fingerprint']==y['annual_fingerprint']
            dynamic_same=x['dynamic_fingerprint']==y['dynamic_fingerprint']
            if x['status']!=y['status']: diff=['evaluation_outcome']
            elif x['status']=='REJECTED': diff=[] if x['rejection_reason']==y['rejection_reason'] else ['rejection_reason']
            else: diff=compare(x['output'],y['output'])
            r.update(annual_same=annual_same,dynamic_same=dynamic_same,differences=diff,
                     source=y['source'],status='ANNUAL CHANGED' if not annual_same else
                     'DYNAMIC DRIFT' if not dynamic_same else 'MISMATCH' if diff else 'MATCH')
        rows.append(r)
    d,h=direct['wall_seconds'],hybrid['wall_seconds']
    counts={s:sum(r['status']==s for r in rows) for s in ('MATCH','MISMATCH','ANNUAL CHANGED','DYNAMIC DRIFT','NEEDS REVIEW')}
    report={'requested':len(SAMPLE),'direct_wall_seconds':d,'hybrid_wall_seconds':h,
            'wall_savings_pct':100*(1-h/d) if d>0 else None,
            'direct_annual_bundle_calls':direct['annual_bundle_calls'],'hybrid_annual_bundle_calls':hybrid['annual_bundle_calls'],
            'hybrid_cache_hits':hybrid['cache_hits'],'sec_requests':hybrid['sec_requests'],
            'comparison_counts':counts,'rows':rows,
            'note':'One ordered same-runner trial; excludes setup/seed, includes mapping, SEC checks and equal pacing. Getter counts are not HTTP request counts. Dynamic drift is not parity proof. No promotion.'}
    Path('speed_comparison.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
    return 0 if counts['MATCH']==len(SAMPLE) else 1


class SpeedTests(unittest.TestCase):
    def test_hit_no_annual_fetch(self):
        s=Mock();s.get.return_value=('frames','EXACT DATE');loader=Mock()
        self.assertEqual(select_frames(s,'A',{},loader),('frames','CACHE HIT','EXACT DATE',0))
        loader.assert_not_called()
    def test_invalid_fetch(self):
        s=Mock();s.get.side_effect=ValueError('expired');loader=Mock(return_value='fresh')
        self.assertEqual(select_frames(s,'A',{},loader),('fresh','LIVE FALLBACK','unavailable or invalid cache',1))
        loader.assert_called_once()
    def test_no_marker(self):
        s=Mock();loader=Mock(return_value='fresh')
        self.assertEqual(select_frames(s,'A',None,loader)[1],'LIVE FALLBACK')
        s.get.assert_not_called()
    def test_failed_live_fetch(self):
        s=Mock();loader=Mock(side_effect=RuntimeError('provider error'))
        self.assertRaises(RuntimeError,select_frames,s,'A',None,loader)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['direct','hybrid','review'])
    p.add_argument('--root',type=Path);p.add_argument('--reference-dir',type=Path)
    a=p.parse_args()
    if a.mode=='review':
        raise SystemExit(review(json.loads(Path('speed_direct.json').read_text()),json.loads(Path('speed_hybrid.json').read_text())))
    raise SystemExit(timed(a.mode,a.root,a.reference_dir))
