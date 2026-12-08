"""Research-only 50-company SEC data/cache benchmark, not a return backtest."""
import json
import os
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# Fixed convenience sample, not historical index membership or a trading universe.
SAMPLE = tuple('AAPL MSFT PG KO GOOGL WMT PEP HD COST META INTC BA NVDA AMD AVGO QCOM TXN AMZN TSLA F GM NKE SBUX MCD TGT LOW DIS NFLX CMCSA T VZ XOM CVX COP SLB CAT DE GE HON UPS FDX UNP LMT RTX JNJ PFE MRK ABBV AMGN UNH'.split())


def resolve(mapping, tickers):
    if len(set(tickers)) != len(tickers):
        raise ValueError('duplicate sample ticker')
    lookup = {}
    for item in mapping.values():
        t, cik = item['ticker'].upper(), item['cik_str']
        if t in lookup and lookup[t] != cik:
            raise ValueError('ambiguous SEC ticker mapping')
        lookup[t] = cik
    resolved = {t:lookup[t] for t in tickers if t in lookup}
    if len(set(resolved.values())) != len(resolved):
        raise ValueError('duplicate issuer in sample')
    return resolved, [t for t in tickers if t not in resolved]


def counters(client):
    return {k:dict(getattr(client,k)) for k in ('requests','bytes','errors')}


def delta(before, after):
    return {k:{t:after[k][t]-v for t,v in d.items()} for k,d in before.items()}


def run_pass(client, cache, resolved, missing, asof, refresh_fn, measure_fn, clock=time.monotonic):
    started = clock()
    before = counters(client)
    rows = [{'ticker':t,'status':'UNMAPPED','source':'NONE','annual_usable':False} for t in missing]
    for ticker,cik in resolved.items():
        if client.blocked:
            rows.append({'ticker':ticker,'status':'NOT ATTEMPTED','source':'NONE','annual_usable':False})
            continue
        r = refresh_fn(cache,cik,lambda k:client.get(k,'submissions'),lambda k:client.get(k,'facts'))
        entry = {'ticker':ticker,'status':r['status'],'source':r['source'],'annual_usable':False}
        if r['status']=='READY':
            try:
                entry['annual_years'] = measure_fn(r['facts'],ticker,asof)
                entry['annual_usable'] = entry['annual_years'] >= 3
            except (ValueError, KeyError, TypeError):
                entry['annual_reason'] = 'annual cash-flow history unavailable or ambiguous'
        else:
            entry['reason'] = r.get('reason','refresh failed')
        rows.append(entry)
    return {'elapsed_seconds':round(clock()-started,3),'network':delta(before,counters(client)),
            'ready':sum(r['status']=='READY' for r in rows),'cache_hits':sum(r['source']=='CACHE' for r in rows),
            'annual_usable':sum(r['annual_usable'] for r in rows),'sample_count':len(rows),'blocked':client.blocked,'rows':rows}


def main():
    from research_filing_refresh import SecClient, refresh
    from research_fundamental_cache import FactsCache
    from research_sec_pilot import extract_cashflow, report
    root = Path('.research-sec-cache'); root.mkdir(exist_ok=True)
    output = root/'benchmark.json'
    result = {'sample':list(SAMPLE),'asof':datetime.now(ZoneInfo('America/New_York')).date().isoformat(),
              'note':'response body bytes, not total wire bytes; first pass may restore a prior cache; not a return backtest'}
    try:
        client = SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
        mapping = client.ticker_map()
        resolved,missing = resolve(mapping,SAMPLE)
        result['ticker_map_network'] = counters(client)
        cache = FactsCache(root/'facts.sqlite',ttl=72*3600)
        def measure(facts,ticker,asof):
            rows,_ = extract_cashflow(facts,ticker)
            return report(rows,ticker,asof)['years']
        for phase in ('first_pass','repeat_pass'):
            result[phase] = run_pass(client,cache,resolved,missing,result['asof'],refresh,measure)
            if client.blocked:
                break
        final = result.get('repeat_pass',result['first_pass'])
        result['status'] = 'BLOCKED' if client.blocked else ('COMPLETE' if final['ready']==final['sample_count'] else 'PARTIAL')
    except Exception as exc:
        result.update(status='ERROR',error_type=type(exc).__name__)
    output.write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({k:({a:b for a,b in v.items() if a!='rows'} if isinstance(v,dict) else v) for k,v in result.items()},indent=2))
    return 0 if result['status'] in ('COMPLETE','PARTIAL') and result.get('repeat_pass',{}).get('ready',0)>0 else 1


class BenchmarkTests(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(len(SAMPLE),50); self.assertEqual(len(set(SAMPLE)),50)
    def test_mapping(self):
        self.assertEqual(resolve({'0':{'ticker':'A','cik_str':1}},['A','B']),({'A':1},['B']))
    def test_ambiguous(self):
        self.assertRaises(ValueError,resolve,{'0':{'ticker':'A','cik_str':1},'1':{'ticker':'A','cik_str':2}},['A'])
    def test_duplicate_issuer(self):
        self.assertRaises(ValueError,resolve,{'0':{'ticker':'A','cik_str':1},'1':{'ticker':'B','cik_str':1}},['A','B'])
    def test_pass(self):
        class Client:
            blocked=False
            requests={'submissions':0,'facts':0}; bytes={'submissions':0,'facts':0}; errors={'submissions':0,'facts':0}
            def get(self,k,kind):
                self.requests[kind]+=1; self.bytes[kind]+=100; return {'k':k}
        c=Client()
        def refresh(cache,cik,s,f):
            s(cik); return {'status':'READY','source':'REFRESH','facts':f(cik)}
        r=run_pass(c,None,{'A':1},['B'],'2026-12-08',refresh,lambda f,t,d:4)
        self.assertEqual((r['ready'],r['annual_usable'],r['sample_count']),(1,1,2))
        self.assertEqual(r['network']['bytes'],{'submissions':100,'facts':100})
    def test_blocked(self):
        class Client:
            blocked=True
            requests={}; bytes={}; errors={}
        r=run_pass(Client(),None,{'A':1},[],'2026-12-08',None,None)
        self.assertEqual(r['rows'][0]['status'],'NOT ATTEMPTED'); self.assertEqual(r['ready'],0)
    def test_incomplete_annual(self):
        class Client:
            blocked=False
            requests={}; bytes={}; errors={}
        def measure(*args): raise ValueError('missing')
        r=run_pass(Client(),None,{'A':1},[],'2026-12-08',lambda *a:{'status':'READY','source':'CACHE','facts':{}},measure)
        self.assertEqual((r['ready'],r['cache_hits'],r['annual_usable']),(1,1,0))


if __name__=='__main__':
    import sys
    if '--live' in sys.argv:
        raise SystemExit(main())
    unittest.main()
