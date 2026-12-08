"""Hybrid research pilot: verified annual cache or fresh Yahoo V6 inputs.
Dates are never rewritten. A date-label exception is tied to the exact SEC
filing marker and fingerprint of all three Yahoo statements. Fresh comparison
is mandatory in shadow; no production qualification, alerts, or trades.
"""
import argparse
import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf
from research_shadow_replay import SAMPLE, REFERENCE, STATEMENTS, pack, unpack, canonical, outcome, utc_now
from research_persistent_shadow import Store, TTL, filing_marker, validate_annual, fingerprint, compare_outcomes, annual
from research_period_alignment import diagnose, AlignmentTests
from research_filing_refresh import SecClient
from research_sec_benchmark import resolve

SCHEMA='hybrid-shadow-v1'


def verify_dates(frames,marker,now,proof=None):
    if proof is None:
        validate_annual(frames,marker,now)
        return
    if proof.get('marker')!=marker or proof.get('fingerprint')!=fingerprint(frames):
        raise ValueError('proof identity mismatch')
    report=proof['diagnostic']
    if (report.get('status')!='DATE LABEL CANDIDATE' or
            report.get('sec_fiscal_end')!=marker['annual_end'] or
            report.get('accession') not in marker['accessions']):
        raise ValueError('proof filing mismatch')
    rows=report['statements']
    if len(rows)!=3 or [r['statement'] for r in rows]!=list(STATEMENTS):
        raise ValueError('proof incomplete')
    for r in rows:
        delta=(date.fromisoformat(r['latest_column'])-date.fromisoformat(marker['annual_end'])).days
        if (not r['anchor_matches'] or r['latest_column']!=r['latest_populated_column'] or
                abs(delta)>7 or delta!=r['days_from_sec'] or
                date.fromisoformat(r['latest_column'])>=now.date()):
            raise ValueError('unverified fiscal label')
    # Bind the diagnostic to the exact bytes/values; no automatic mapping for
    # another filing, company, fiscal year, or vendor revision.


def build_proof(cik,submissions,facts,frames,now):
    marker=filing_marker(cik,submissions)
    report=diagnose(cik,submissions,facts,frames)
    proof={'marker':marker,'fingerprint':fingerprint(frames),'diagnostic':report}
    verify_dates(frames,marker,now,proof)
    return proof


class HybridStore(Store):
    def put(self,symbol,marker,frames,proof=None):
        now=self.clock()
        verify_dates(frames,marker,now,proof)
        p={'schema':SCHEMA,'marker':marker,'proof':proof,
           'bundle':json.loads(pack(symbol,frames,now))}
        raw=canonical({'payload':p,'sha256':hashlib.sha256(canonical(p).encode()).hexdigest()})
        path=self.path(symbol)
        with tempfile.NamedTemporaryFile(mode='w',dir=self.root,encoding='utf-8',delete=False) as f:
            f.write(raw);tmp=Path(f.name)
        try: os.replace(tmp,path)
        finally: tmp.unlink(missing_ok=True)
    def get(self,symbol,marker):
        envelope=json.loads(self.path(symbol).read_text(encoding='utf-8'))
        p=envelope['payload']
        if hashlib.sha256(canonical(p).encode()).hexdigest()!=envelope['sha256']:
            raise ValueError('checksum mismatch')
        if p['schema']!=SCHEMA or p['marker']!=marker:
            raise ValueError('changed filing marker')
        captured=datetime.fromisoformat(p['bundle']['payload']['captured_at'])
        now=self.clock()
        if not 0<=(now-captured).total_seconds()<=TTL: raise ValueError('expired cache')
        frames=unpack(canonical(p['bundle']),symbol,captured)
        verify_dates(frames,marker,now,p['proof'])
        return frames, 'VERIFIED LABEL' if p['proof'] is not None else 'EXACT DATE'


def choose_cached(store,symbol,marker,fresh):
    """Mandatory fresh verification during shadow, not a live speed benchmark."""
    if marker is None: return fresh,'LIVE FALLBACK','filing check unavailable'
    try:
        cached,kind=store.get(symbol,marker)
    except (ValueError,OSError,KeyError,TypeError):
        return fresh,'LIVE FALLBACK','invalid or missing cache'
    if fingerprint(cached)!=fingerprint(fresh):
        store.path(symbol).unlink(missing_ok=True)
        return fresh,'LIVE FALLBACK','vendor statements changed'
    return cached,'CACHE HIT',kind


def pilot(phase,root,reference_dir):
    from research_shadow_replay import load_engine
    engine=load_engine(reference_dir/'engine.py')
    store=HybridStore(root)
    client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
    try: mapping,missing=resolve(client.ticker_map(),tuple(SAMPLE))
    except Exception: mapping,missing={},list(SAMPLE)
    rows=[]
    for symbol,sector in SAMPLE.items():
        start=time.perf_counter(); row={'symbol':symbol,'status':'NEEDS REVIEW'}
        try:
            cik=mapping.get(symbol);marker=None;submissions=None
            if cik is not None and not client.blocked:
                try:
                    submissions=client.get(cik,'submissions')
                    marker=filing_marker(cik,submissions)
                except Exception: pass
            ticker=yf.Ticker(symbol)
            dynamic=(ticker.info,dict(ticker.fast_info)); history=engine.history(symbol)
            if not dynamic[0] or not dynamic[1]: raise ValueError('dynamic data incomplete')
            t=time.perf_counter();fresh=annual(ticker)
            row['fresh_annual_seconds']=time.perf_counter()-t
            # Verify annual frames are structurally valid even on live fallback.
            fingerprint(fresh)
            baseline=outcome(engine,symbol,sector,(*dynamic,*fresh),history)
            if marker is not None:
                try:
                    after=filing_marker(cik,client.get(cik,'submissions'))
                    if after!=marker: marker=None
                except Exception: marker=None
            if phase=='cold' and marker is not None:
                try:
                    proof=None
                    try: validate_annual(fresh,marker,utc_now())
                    except ValueError:
                        proof=build_proof(cik,submissions,client.get(cik,'facts'),fresh,utc_now())
                        if filing_marker(cik,client.get(cik,'submissions'))!=marker:
                            raise ValueError('filing changed during proof')
                    store.put(symbol,marker,fresh,proof)
                    row['seed']='VERIFIED LABEL' if proof is not None else 'EXACT DATE'
                except Exception as exc:
                    store.path(symbol).unlink(missing_ok=True)
                    row['seed']='NOT CACHED';row['seed_error']=type(exc).__name__
            t=time.perf_counter()
            chosen,source,reason=choose_cached(store,symbol,marker,fresh)
            row.update(source=source,reason=reason,cache_selection_seconds=time.perf_counter()-t)
            candidate=outcome(engine,symbol,sector,(*dynamic,*chosen),history)
            diff=compare_outcomes(baseline,candidate)
            row.update(status='MATCH' if not diff else 'MISMATCH',differences=diff,
                       evaluation=baseline['status'])
            if diff: store.path(symbol).unlink(missing_ok=True)
        except Exception as exc:
            row['error_type']=type(exc).__name__
        row['elapsed_seconds']=time.perf_counter()-start;rows.append(row)
        if 'ratelimit' in row.get('error_type','').lower(): break
        time.sleep(1)
    report={'phase':phase,'reference':REFERENCE,'requested':len(SAMPLE),'attempted':len(rows),
            'matched':sum(r['status']=='MATCH' for r in rows),
            'mismatched':sum(r['status']=='MISMATCH' for r in rows),
            'needs_review':sum(r['status']=='NEEDS REVIEW' for r in rows),
            'cache_hits':sum(r.get('source')=='CACHE HIT' for r in rows),
            'verified_label_hits':sum(r.get('source')=='CACHE HIT' and r.get('reason')=='VERIFIED LABEL' for r in rows),
            'live_fallback':sum(r.get('source')=='LIVE FALLBACK' for r in rows),
            'sec_requests':client.requests,'rows':rows,
            'note':'Fresh annual data always fetched for shadow verification; no actual network savings measured, no date rewriting or production output. Same-runner two-process test.'}
    Path('hybrid_'+phase+'.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(report,indent=2,allow_nan=False))
    return 0 if report['matched']==len(SAMPLE) and report['cache_hits']>0 else 1


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.now=datetime(2026,12,8,tzinfo=timezone.utc)
        self.store=HybridStore(self.tmp.name,lambda:self.now)
        self.s,self.f,self.frames=AlignmentTests().fixture()
        self.marker=filing_marker(1,self.s)
        self.proof=build_proof(1,self.s,self.f,self.frames,self.now)
    def put(self): self.store.put('A',self.marker,self.frames,self.proof)
    def test_verified_label(self):
        self.put();frames,kind=self.store.get('A',self.marker)
        self.assertEqual(kind,'VERIFIED LABEL')
        self.assertEqual(fingerprint(frames),fingerprint(self.frames))
    def test_no_proof(self):
        self.assertRaises(ValueError,self.store.put,'A',self.marker,self.frames)
    def test_wrong_filing(self):
        self.put();self.assertRaises(ValueError,self.store.get,'A',{**self.marker,'accessions':['new']})
    def test_changed_values(self):
        self.frames[0].iloc[0,0]=999
        self.assertRaises(ValueError,self.store.put,'A',self.marker,self.frames,self.proof)
    def test_missing_anchor(self):
        self.f['facts']['us-gaap'].pop('Assets')
        self.assertRaises(ValueError,build_proof,1,self.s,self.f,self.frames,self.now)
    def test_expired(self):
        self.put();self.now+=timedelta(hours=49)
        self.assertEqual(choose_cached(self.store,'A',self.marker,self.frames)[1],'LIVE FALLBACK')
    def test_missing_marker(self):
        self.put();self.assertEqual(choose_cached(self.store,'A',None,self.frames)[1],'LIVE FALLBACK')
    def test_changed_vendor(self):
        self.put();self.frames[0].iloc[0,0]=999
        self.assertEqual(choose_cached(self.store,'A',self.marker,self.frames)[1],'LIVE FALLBACK')
        self.assertFalse(self.store.path('A').exists())
    def test_reopen(self):
        self.put();self.now+=timedelta(hours=25)
        s=HybridStore(self.tmp.name,lambda:self.now)
        self.assertEqual(choose_cached(s,'A',self.marker,self.frames)[1],'CACHE HIT')
    def test_exact_date(self):
        s,f,frames=AlignmentTests().fixture(0)
        marker=filing_marker(1,s);self.store.put('A',marker,frames)
        self.assertEqual(self.store.get('A',marker)[1],'EXACT DATE')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['cold','warm'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--reference-dir',type=Path,required=True)
    a=p.parse_args();raise SystemExit(pilot(a.phase,a.root,a.reference_dir))
