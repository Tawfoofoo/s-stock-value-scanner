"""Private-directory, cross-session research pilot. No scheduled production job.
Every day fetch fresh Yahoo inputs as control. Independently try the prior cache
before reseeding. Record mismatches even when live fallback saves the result.
Never upload raw statements or qualify a production stock. Run only with
permission to retain provider data in the chosen private local directory.
"""
import argparse
import json
import os
import subprocess
import time
import unittest
from collections import Counter
from datetime import date, datetime, time as walltime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import yfinance as yf
from research_shadow_replay import REFERENCE, canonical, load_engine, outcome, utc_now
from research_persistent_shadow import annual, fingerprint, filing_marker, validate_annual, compare_outcomes
from research_hybrid_shadow import HybridStore, build_proof
from research_filing_refresh import SecClient
from research_sec_benchmark import resolve
from research_hybrid_scale import cohort

SCHEMA='daily-shadow-v2'
MIN_HIT_SHARE=.70  # Research threshold, not an accuracy waiver.
NY=ZoneInfo('America/New_York')


def completed_session(now,history):
    local=now.astimezone(NY)
    if local.weekday()>=5 or local.time()<walltime(16,30) or history.empty:
        raise ValueError('not a completed US trading session')
    last=history.index[-1]
    if last.tzinfo is not None: last=last.tz_convert(NY)
    if last.date()!=local.date(): raise ValueError('reference bar missing for session')
    return local.date().isoformat()


def prior_candidate(store,symbol,marker,fresh,evaluate,baseline):
    if marker is None: return {'source':'LIVE FALLBACK','reason':'filing check unavailable','status':'MATCH','reseed':False}
    try:
        cached,kind=store.get(symbol,marker)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        reason=str(exc) if isinstance(exc,ValueError) else 'cache absent or invalid'
        return {'source':'LIVE FALLBACK','reason':reason,'status':'MATCH','reseed':True}
    # Observe the hypothetical cached outcome *before* fallback. Do not
    # classify a vendor revision as a successful cache hit.
    try:
        identical=fingerprint(cached)==fingerprint(fresh)
        differences=compare_outcomes(baseline,evaluate(cached))
    except Exception as exc:
        return {'source':'LIVE FALLBACK','reason':'cached evaluation failed',
                'status':'MISMATCH','reseed':True,'error_type':type(exc).__name__}
    if not identical or differences:
        return {'source':'LIVE FALLBACK','reason':'vendor statements changed' if not identical else 'evaluation differs',
                'status':'MISMATCH','differences':differences,'reseed':True}
    return {'source':'CACHE HIT','reason':kind,'status':'MATCH','reseed':False}


def daily_report(session,selected,excluded,rows):
    by={r['symbol']:r for r in rows}
    if len(by)!=len(rows) or not set(by)<=set(selected):
        raise ValueError('duplicate or unexpected ticker')
    counts=Counter(r['status'] for r in rows)
    complete=bool(selected) and len(rows)==len(selected) and counts['MATCH']==len(selected)
    hits=sum(r.get('source')=='CACHE HIT' and r['status']=='MATCH' for r in rows)
    hit_share=hits/len(selected) if selected else 0
    return {'schema':SCHEMA,'reference':REFERENCE,'session':session,
            'captured_utc':utc_now().isoformat(),'selected':selected,'excluded':excluded,
            'rows':rows,'counts':dict(counts),'cache_hits':hits,'cache_hit_share':hit_share,
            'qualifying_cache_day':complete and hit_share>=MIN_HIT_SHARE,
            'live_fallbacks':sum(r.get('source')=='LIVE FALLBACK' for r in rows),
            'complete_clean_day':complete,
            'note':'Same-input parity with fresh verification; no real network savings measured here. Fallback is not a cache hit. No production promotion.'}


def ledger(reports,selected):
    dates=set();clean=0;qualified=0;hits=0;issues=0;changed=0
    for r in sorted(reports,key=lambda r:r['session']):
        day=r['session'];date.fromisoformat(day)
        if day in dates or r['schema']!=SCHEMA or r['reference']!=REFERENCE or r['selected']!=selected:
            raise ValueError('duplicate session or incompatible report')
        dates.add(day)
        computed=daily_report(day,selected,r['excluded'],r['rows'])
        if any(computed[k]!=r[k] for k in ('complete_clean_day','cache_hits','cache_hit_share','qualifying_cache_day')):
            raise ValueError('inconsistent report summary')
        # A failed day resets the clean-run counter. Missing trading dates
        # are not claimed to be consecutive; an operator must review gaps.
        clean=clean+1 if computed['complete_clean_day'] else 0
        if not computed['complete_clean_day']: qualified=0
        elif computed['qualifying_cache_day']: qualified+=1
        hits+=computed['cache_hits']
        issues+=sum(x['status']!='MATCH' for x in r['rows'])
        changed+=sum(x.get('reason')=='changed filing marker' for x in r['rows'])
    return {'recorded_sessions':len(dates),'clean_days_since_last_failure':clean,
            'cache_hits_total':hits,'observed_issues':issues,'filing_invalidations':changed,
            'qualifying_cache_days_since_last_failure':qualified,
            'ten_qualifying_cache_days':qualified>=10,'minimum_hit_share':MIN_HIT_SHARE,
            'decision':'REVIEW ONLY',
            'note':'Only clean sessions with at least 70% verified cache hits count toward ten. Seed and all-live days do not count. Check missing sessions, filing-change and failure scenarios, speed and rollback.'}


def private_root(root,reference):
    root=root.resolve()
    for checkout in (Path(__file__).resolve().parent,reference.resolve()):
        if root==checkout or checkout in root.parents:
            raise ValueError('cache must be outside repository checkouts')
    root.mkdir(parents=True,exist_ok=True)
    return root


def check_reference(reference):
    actual=subprocess.check_output(['git','-C',str(reference),'rev-parse','HEAD'],text=True).strip()
    if actual!=REFERENCE: raise ValueError('wrong production reference')
    subprocess.run(['git','-C',str(reference),'diff','--exit-code','HEAD','--',
                    'engine.py','cdc_hybrid.py','data/latest_scan.csv','data/scan_errors.csv'],check=True,stdout=subprocess.DEVNULL)


def run_day(root,reference):
    root=private_root(root,reference);check_reference(reference)
    lock=root/'running.lock'
    lock.mkdir()  # atomic exclusion; inspect and remove stale lock manually
    try:
        selected,excluded=cohort(reference)
        engine=load_engine(reference/'engine.py')
        session=completed_session(utc_now(),yf.Ticker('SPY').history(period='5d',auto_adjust=True))
        reports=root/'reports';reports.mkdir(exist_ok=True)
        path=reports/(session+'.json')
        if path.exists(): raise ValueError('session already recorded; no overwrite')
        old=[json.loads(p.read_text(encoding='utf-8')) for p in reports.glob('*.json')]
        ledger(old,selected)
        store=HybridStore(root/'annual-cache')
        client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
        try: mapping,_=resolve(client.ticker_map(),tuple(selected))
        except Exception: mapping={}
        rows=[]
        for symbol,sector in selected.items():
            row={'symbol':symbol,'status':'NEEDS REVIEW'}
            try:
                cik=mapping.get(symbol);marker=None;submissions=None
                if cik is not None and not client.blocked:
                    try:
                        submissions=client.get(cik,'submissions')
                        marker=filing_marker(cik,submissions)
                    except Exception: pass
                ticker=yf.Ticker(symbol)
                dynamic=(ticker.info,dict(ticker.fast_info));hist=engine.history(symbol)
                if not dynamic[0] or not dynamic[1]: raise ValueError('dynamic data incomplete')
                completed_session(utc_now(),hist)
                fresh=annual(ticker);fingerprint(fresh)
                def evaluate(frames): return outcome(engine,symbol,sector,(*dynamic,*frames),hist)
                baseline=evaluate(fresh)
                if marker is not None:
                    try:
                        if filing_marker(cik,client.get(cik,'submissions'))!=marker: marker=None
                    except Exception: marker=None
                row.update(prior_candidate(store,symbol,marker,fresh,evaluate,baseline))
                row['baseline_outcome']=baseline['status']
                if baseline['status']=='REJECTED': row['baseline_reason']=baseline['reason']
                if row.pop('reseed'):
                    # Remove invalidated prior values first. Seed only with
                    # freshly captured data and unchanged filing marker.
                    store.path(symbol).unlink(missing_ok=True)
                    try:
                        proof=None
                        try: validate_annual(fresh,marker,utc_now())
                        except ValueError: proof=build_proof(cik,submissions,client.get(cik,'facts'),fresh,utc_now())
                        if filing_marker(cik,client.get(cik,'submissions'))!=marker:
                            raise ValueError('filing changed during reseed')
                        store.put(symbol,marker,fresh,proof)
                        row['reseed_status']='SEEDED'
                    except Exception as exc:
                        row['reseed_status']='NOT CACHED';row['reseed_error']=type(exc).__name__
            except Exception as exc:
                row.update(status='NEEDS REVIEW',error_type=type(exc).__name__)
            rows.append(row)
            if 'ratelimit' in row.get('error_type','').lower(): break
            time.sleep(.5)
        report=daily_report(session,selected,excluded,rows)
        # Exclusive creation protects the audit trail. No raw vendor data in reports.
        with path.open('x',encoding='utf-8') as f: json.dump(report,f,indent=2,allow_nan=False)
        print(json.dumps(ledger(old+[report],selected),indent=2))
        return 0 if report['complete_clean_day'] else 1
    finally: lock.rmdir()


class DailyTests(unittest.TestCase):
    def test_absent_cache(self):
        s=Mock();s.get.side_effect=FileNotFoundError();ev=Mock()
        r=prior_candidate(s,'A',{},'fresh',ev,{})
        self.assertEqual(r['source'],'LIVE FALLBACK');self.assertTrue(r['reseed']);ev.assert_not_called()
    def test_missing_marker(self):
        s=Mock();r=prior_candidate(s,'A',None,'fresh',Mock(),{})
        self.assertFalse(r['reseed']);s.get.assert_not_called()
    def test_vendor_revision(self):
        import pandas as pd
        f=pd.DataFrame([[1]],index=['FCF'],columns=[pd.Timestamp('2025-12-31')])
        g=f.copy();g.iloc[0,0]=2
        s=Mock();s.get.return_value=((f,f,f),'EXACT DATE')
        base={'status':'REJECTED','reason':'Non-positive normalized FCF'}
        r=prior_candidate(s,'A',{},(g,f,f),Mock(return_value=base),base)
        self.assertEqual((r['source'],r['status']),('LIVE FALLBACK','MISMATCH'))
    def test_ledger_no_double_count(self):
        r=daily_report('2026-12-08',{'A':'IT'},{},[{'symbol':'A','status':'MATCH','source':'CACHE HIT'}])
        self.assertRaises(ValueError,ledger,[r,r],{'A':'IT'})
    def test_missing_not_clean(self):
        r=daily_report('2026-12-08',{'A':'IT','B':'IT'},{},[{'symbol':'A','status':'MATCH'}])
        self.assertFalse(r['complete_clean_day'])
    def test_ten_days_not_promotion(self):
        selected={'A':'IT'}
        r=[daily_report((date(2026,11,1)+timedelta(days=i)).isoformat(),selected,{},
                        [{'symbol':'A','status':'MATCH','source':'CACHE HIT'}]) for i in range(10)]
        result=ledger(r,selected)
        self.assertTrue(result['ten_qualifying_cache_days']);self.assertEqual(result['decision'],'REVIEW ONLY')
    def test_all_live_does_not_qualify(self):
        selected={'A':'IT'}
        r=[daily_report((date(2026,11,1)+timedelta(days=i)).isoformat(),selected,{},
                        [{'symbol':'A','status':'MATCH','source':'LIVE FALLBACK'}]) for i in range(10)]
        result=ledger(r,selected)
        self.assertEqual(result['clean_days_since_last_failure'],10)
        self.assertFalse(result['ten_qualifying_cache_days'])
    def test_hit_share_boundary(self):
        selected={str(i):'IT' for i in range(10)}
        rows=[{'symbol':str(i),'status':'MATCH','source':'CACHE HIT' if i<7 else 'LIVE FALLBACK'} for i in range(10)]
        self.assertTrue(daily_report('2026-12-08',selected,{},rows)['qualifying_cache_day'])
        rows[6]['source']='LIVE FALLBACK'
        self.assertFalse(daily_report('2026-12-08',selected,{},rows)['qualifying_cache_day'])
    def test_mismatch_resets_gate(self):
        selected={'A':'IT'}
        a=daily_report('2026-12-07',selected,{},[{'symbol':'A','status':'MATCH','source':'CACHE HIT'}])
        b=daily_report('2026-12-08',selected,{},[{'symbol':'A','status':'MISMATCH','source':'LIVE FALLBACK'}])
        self.assertEqual(ledger([a,b],selected)['qualifying_cache_days_since_last_failure'],0)
    def test_incomplete_session(self):
        import pandas as pd
        d=pd.DataFrame({'Close':[1]},index=pd.to_datetime(['2026-12-07']))
        self.assertRaises(ValueError,completed_session,datetime(2026,12,8,22,tzinfo=timezone.utc),d)
    def test_before_close(self):
        import pandas as pd
        d=pd.DataFrame({'Close':[1]},index=pd.to_datetime(['2026-12-08']))
        self.assertRaises(ValueError,completed_session,datetime(2026,12,8,19,tzinfo=timezone.utc),d)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True)
    p.add_argument('--reference-dir',type=Path,required=True)
    p.add_argument('--confirm-private-storage',action='store_true',required=True)
    a=p.parse_args();raise SystemExit(run_day(a.root,a.reference_dir))
