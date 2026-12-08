"""Same-provider V6 cache replay, research only.

Freeze Yahoo Finance statements, live info/fast_info and OHLCV once per ticker.
Only the annual statements are serialized. Replay the *pinned* V6 evaluator on
the identical in-memory dynamic inputs. No production writes or LINE alerts.
This measures serialization parity/overhead, not live API savings or freshness.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import math
import numbers
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

SCHEMA='v6-yahoo-annual-json-v1'
REFERENCE='31c493fdfa5a30e253d515232f5587494b47bdd7'
SAMPLE={'AAPL':'Information Technology','MSFT':'Information Technology',
        'PG':'Consumer Staples','KO':'Consumer Staples','GOOGL':'Communication Services',
        'WMT':'Consumer Staples','HD':'Consumer Discretionary','META':'Communication Services',
        'INTC':'Information Technology','BA':'Industrials','MCD':'Consumer Discretionary',
        'VZ':'Communication Services'}
STATEMENTS=('cashflow','balance_sheet','income_stmt')
EXACT={'Quality Score','Technical Score','FCF years'}
TTL=3600


def utc_now():
    return datetime.now(timezone.utc)


def scalar(v):
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v,(bool,np.bool_)):
        raise ValueError('boolean statement value')
    if isinstance(v,numbers.Integral):
        return int(v)
    if isinstance(v,numbers.Real):
        f=float(v)
        if math.isnan(f): return None
        if not math.isfinite(f): raise ValueError('nonfinite statement value')
        return f
    raise ValueError('unsupported statement cell type')


def encode_frame(frame):
    if not isinstance(frame,pd.DataFrame) or frame.empty:
        raise ValueError('missing annual statement')
    if not all(isinstance(x,str) and x for x in frame.index):
        raise ValueError('invalid statement row label')
    dates=pd.to_datetime(frame.columns,utc=True,errors='coerce')
    if dates.isna().any() or len(set(dates))!=len(dates) or len(set(x.date() for x in dates))!=len(dates):
        raise ValueError('invalid or duplicate statement dates')
    return {'rows':list(frame.index),'dates':[x.isoformat() for x in dates],
            'values':[[scalar(v) for v in row] for row in frame.itertuples(index=False,name=None)]}


def decode_frame(obj):
    if not isinstance(obj,dict) or set(obj)!= {'rows','dates','values'}:
        raise ValueError('invalid frame schema')
    rows,dates,values=(obj[k] for k in ('rows','dates','values'))
    if not all(isinstance(x,list) and x for x in (rows,dates,values)):
        raise ValueError('empty frame')
    if len(rows)!=len(values) or any(not isinstance(r,list) or len(r)!=len(dates) for r in values):
        raise ValueError('invalid frame shape')
    if any(not isinstance(x,str) for x in dates):
        raise ValueError('invalid date type')
    frame=pd.DataFrame([[scalar(v) for v in row] for row in values],
                       index=rows,columns=dates,dtype=object)
    # Re-encode to validate labels, dates and cells; no executable deserialization.
    if encode_frame(frame)!=obj:
        raise ValueError('noncanonical frame')
    return frame


def canonical(obj):
    return json.dumps(obj,ensure_ascii=True,allow_nan=False,separators=(',',':'),sort_keys=True)


def pack(symbol,frames,captured_at):
    if len(frames)!=3 or not isinstance(symbol,str) or not symbol:
        raise ValueError('invalid statement bundle')
    if captured_at.tzinfo is None:
        raise ValueError('timestamp must be timezone aware')
    payload={'schema':SCHEMA,'provider':'yfinance','reference':REFERENCE,
             'symbol':symbol,'captured_at':captured_at.astimezone(timezone.utc).isoformat(),
             'statements':{k:encode_frame(v) for k,v in zip(STATEMENTS,frames)}}
    return canonical({'payload':payload,'sha256':hashlib.sha256(canonical(payload).encode()).hexdigest()})


def unpack(raw,symbol,now,ttl=TTL):
    envelope=json.loads(raw)
    if not isinstance(envelope,dict) or set(envelope)!= {'payload','sha256'}:
        raise ValueError('invalid cache envelope')
    p=envelope['payload']
    if hashlib.sha256(canonical(p).encode()).hexdigest()!=envelope['sha256']:
        raise ValueError('cache checksum mismatch')
    if p.get('schema')!=SCHEMA or p.get('provider')!='yfinance' or p.get('reference')!=REFERENCE or p.get('symbol')!=symbol:
        raise ValueError('cache identity mismatch')
    captured=datetime.fromisoformat(p['captured_at'])
    if captured.tzinfo is None or now.tzinfo is None or not 0<ttl<=TTL:
        raise ValueError('invalid cache clock')
    age=(now-captured).total_seconds()
    if not 0<=age<=ttl: raise ValueError('expired or future cache')
    if set(p['statements'])!=set(STATEMENTS): raise ValueError('incomplete statement bundle')
    return tuple(decode_frame(p['statements'][k]) for k in STATEMENTS)


def compare(a,b):
    differences=[]
    for key in sorted(set(a)|set(b)):
        if key not in a or key not in b: differences.append(key);continue
        x,y=a[key],b[key]
        if isinstance(x,(bool,np.bool_)) or isinstance(y,(bool,np.bool_)):
            same=isinstance(x,(bool,np.bool_)) and isinstance(y,(bool,np.bool_)) and bool(x)==bool(y)
        elif key in EXACT or x is None or y is None or isinstance(x,str) or isinstance(y,str):
            same=x==y
        elif isinstance(x,numbers.Real) and isinstance(y,numbers.Real):
            same=math.isclose(float(x),float(y),rel_tol=1e-9,abs_tol=1e-8)
        else:
            same=False
        if not same: differences.append(key)
    return differences


def evaluate_frozen(engine,symbol,sector,bundle,history):
    # Never persist price, info or fast_info. Copies protect both evaluations
    # against accidental mutation by the evaluator.
    with patch.object(engine,'fundamentals',return_value=copy.deepcopy(bundle)), \
         patch.object(engine,'history',return_value=history.copy(deep=True)):
        return engine.evaluate(symbol,sector=sector)


# Only documented deterministic V6 data/valuation rejections count as comparable.
# Unexpected exceptions, cache errors, missing data and provider failures remain review.
REJECTION_EXACT={
    'Non-positive normalized FCF',
    'Non-positive/invalid Base Fair Value',
    'Invalid price/shares',
    'Stale annual FCF statements',
    'Missing annual FCF (direct and CFO/capex unavailable)',
}


def outcome(engine,symbol,sector,bundle,history):
    try:
        output,indicators=evaluate_frozen(engine,symbol,sector,bundle,history)
        return {'status':'OK','output':output,'indicators':indicators}
    except ValueError as exc:
        reason=str(exc)
        if reason in REJECTION_EXACT or reason.startswith('Insufficient consecutive annual FCF history (<3 years); found='):
            return {'status':'REJECTED','reason':reason}
        raise


def replay(engine,symbol,sector,bundle,history,directory,captured_at):
    start=time.perf_counter()
    baseline=outcome(engine,symbol,sector,bundle,history)
    baseline_s=time.perf_counter()-start
    start=time.perf_counter()
    raw=pack(symbol,bundle[2:],captured_at)
    path=directory/(symbol+'.json')
    path.write_text(raw,encoding='utf-8')
    write_s=time.perf_counter()-start
    start=time.perf_counter()
    frames=unpack(path.read_text(encoding='utf-8'),symbol,utc_now())
    read_s=time.perf_counter()-start
    start=time.perf_counter()
    alternate=outcome(engine,symbol,sector,(*bundle[:2],*frames),history)
    replay_s=time.perf_counter()-start
    if baseline['status']!='OK' or alternate['status']!='OK':
        same=(baseline['status']==alternate['status']=='REJECTED' and baseline['reason']==alternate['reason'])
        return {'symbol':symbol,'status':'MATCHED REJECTION' if same else 'MISMATCH',
                'differences':[] if same else ['evaluation_outcome'],
                'baseline_outcome':baseline['status'],'candidate_outcome':alternate['status'],
                'baseline_reason':baseline.get('reason'),'candidate_reason':alternate.get('reason'),
                'baseline_evaluate_seconds':baseline_s,'cache_write_seconds':write_s,
                'cache_read_seconds':read_s,'replay_evaluate_seconds':replay_s,
                'bytes':path.stat().st_size}
    original,original_ind=baseline['output'],baseline['indicators']
    candidate,candidate_ind=alternate['output'],alternate['indicators']
    diff=compare(original,candidate)
    try:
        pd.testing.assert_frame_equal(original_ind,candidate_ind,check_exact=True)
    except AssertionError: diff.append('indicator_frame')
    return {'symbol':symbol,'status':'MATCH' if not diff else 'MISMATCH',
            'differences':diff,'quality':original['Quality Score'],
            'eligible':original['Eligible'],'base_fair_value':original['Base FV ($)'],
            'cdc_zone':original['CDC Zone'],'baseline_evaluate_seconds':baseline_s,
            'cache_write_seconds':write_s,'cache_read_seconds':read_s,
            'replay_evaluate_seconds':replay_s,'bytes':path.stat().st_size}


def load_engine(path):
    path=path.resolve()
    sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location('pinned_v6_engine',path)
    engine=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return engine


def live(reference_dir):
    engine=load_engine(reference_dir/'engine.py')
    rows=[]
    with tempfile.TemporaryDirectory(prefix='research-shadow-') as tmp:
        directory=Path(tmp)
        for symbol,sector in SAMPLE.items():
            start=time.perf_counter()
            stage='capture'
            try:
                # One provider input capture, no second live data fetch.
                bundle=engine.fundamentals(symbol)
                history=engine.history(symbol)
                captured=utc_now()
                elapsed=time.perf_counter()-start
                stage='replay'
                r=replay(engine,symbol,sector,bundle,history,directory,captured)
                r['capture_seconds']=elapsed
            except Exception as exc:
                r={'symbol':symbol,'status':'NEEDS REVIEW','stage':stage,
                   'error_type':type(exc).__name__,'elapsed_seconds':time.perf_counter()-start}
                rows.append(r)
                if 'ratelimit' in type(exc).__name__.lower(): break
                continue
            rows.append(r)
            time.sleep(1)
    matched=sum(r['status']=='MATCH' for r in rows)
    rejected=sum(r['status']=='MATCHED REJECTION' for r in rows)
    parity=(matched>0 and matched+rejected==len(SAMPLE))
    report={'reference':REFERENCE,'requested':len(SAMPLE),'attempted':len(rows),
            'matched':matched,'matched_rejections':rejected,'mismatched':sum(r['status']=='MISMATCH' for r in rows),
            'needs_review':sum(r['status']=='NEEDS REVIEW' for r in rows),
            'status':'PARITY PILOT PASS' if parity else 'INCOMPLETE OR MISMATCH',
            'rows':rows,
            'note':'Frozen same-provider replay only. No live refresh, persistent cross-run reuse, API savings, or ten-day shadow test. Temporary annual files removed.'}
    Path('shadow_replay_report.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(report,indent=2,allow_nan=False))
    return 0 if parity else 1


class ReplayTests(unittest.TestCase):
    def frame(self):
        return pd.DataFrame([[12345678901234567, None],[3.25,np.nan]],
            index=['A','A'],columns=pd.to_datetime(['2025-12-31','2024-12-31']),dtype=object)
    def test_roundtrip(self):
        f=self.frame();now=utc_now()
        out=unpack(pack('A',(f,f,f),now),'A',now)
        self.assertEqual(encode_frame(out[0]),encode_frame(f))
        self.assertEqual(out[0].iloc[0,0],12345678901234567)
    def test_empty(self):
        self.assertRaises(ValueError,encode_frame,pd.DataFrame())
    def test_duplicate_dates(self):
        f=self.frame();f.columns=[f.columns[0],f.columns[0]]
        self.assertRaises(ValueError,encode_frame,f)
    def test_bad_cell(self):
        f=self.frame();f.iloc[0,0]=float('inf')
        self.assertRaises(ValueError,encode_frame,f)
    def test_expiry(self):
        f=self.frame();now=utc_now();raw=pack('A',(f,f,f),now)
        self.assertRaises(ValueError,unpack,raw,'A',now+timedelta(seconds=TTL+1))
    def test_symbol_mismatch(self):
        f=self.frame();now=utc_now()
        self.assertRaises(ValueError,unpack,pack('A',(f,f,f),now),'B',now)
    def test_tamper(self):
        f=self.frame();now=utc_now();obj=json.loads(pack('A',(f,f,f),now))
        obj['payload']['symbol']='B'
        self.assertRaises(ValueError,unpack,canonical(obj),'B',now)
    def test_comparator(self):
        a={'Quality Score':70,'CDC Buy today':True,'Base FV ($)':10.0}
        self.assertEqual(compare(a,{**a,'Base FV ($)':10.000000001}),[])
        self.assertEqual(compare(a,{**a,'Quality Score':71,'CDC Buy today':1}),['CDC Buy today','Quality Score'])
    def test_expected_rejection_parity(self):
        from types import SimpleNamespace
        def reject(*args,**kwargs): raise ValueError('Non-positive normalized FCF')
        engine=SimpleNamespace(evaluate=reject,fundamentals=None,history=None)
        f=self.frame()
        with tempfile.TemporaryDirectory() as tmp:
            r=replay(engine,'A','Technology',({}, {}, f,f,f),f,Path(tmp),utc_now())
        self.assertEqual(r['status'],'MATCHED REJECTION')
        self.assertEqual(r['baseline_reason'],r['candidate_reason'])
        self.assertNotIn('eligible',r)
    def test_rejection_mismatch(self):
        from types import SimpleNamespace
        engine=SimpleNamespace(fundamentals=None,history=None)
        def reject(*args,**kwargs):
            f=engine.fundamentals('A')[2]
            if isinstance(f.columns[0],str): raise ValueError('Stale annual FCF statements')
            raise ValueError('Non-positive normalized FCF')
        engine.evaluate=reject
        f=self.frame()
        with tempfile.TemporaryDirectory() as tmp:
            r=replay(engine,'A','Technology',({}, {}, f,f,f),f,Path(tmp),utc_now())
        self.assertEqual(r['status'],'MISMATCH')
    def test_unexpected_exception(self):
        from types import SimpleNamespace
        def fail(*args,**kwargs): raise ValueError('unexpected failure')
        engine=SimpleNamespace(evaluate=fail,fundamentals=None,history=None)
        f=self.frame()
        self.assertRaises(ValueError,outcome,engine,'A','Technology',({}, {}, f,f,f),f)
    def test_missing_field(self):
        self.assertEqual(compare({'x':None},{}),['x'])


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--reference-dir',type=Path,required=True)
    a=p.parse_args();raise SystemExit(live(a.reference_dir))
