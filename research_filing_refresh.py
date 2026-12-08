"""Research only: check SEC submission accessions before using cached facts.
The latest filing of each annual/quarterly family is checked, including amendments.
Accession presence is not proof of complete XBRL facts or PIT eligibility.
Use with the existing FactsCache; never imports production scanner or LINE.
"""
import json
import os
import time
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from research_fundamental_cache import FactsCache


def latest_accessions(cik, submissions):
    if FactsCache.key(submissions['cik']) != FactsCache.key(cik):
        raise ValueError('submission CIK mismatch')
    recent = submissions['filings']['recent']
    forms, dates, ids = (recent[k] for k in ('form', 'filingDate', 'accessionNumber'))
    if not all(isinstance(x, list) for x in (forms, dates, ids)) or len({len(forms), len(dates), len(ids)}) != 1:
        raise ValueError('invalid submission arrays')
    latest = {}
    for form, filed, accn in zip(forms, dates, ids):
        if form not in ('10-K', '10-K/A', '10-Q', '10-Q/A'):
            continue
        family = form[:4]
        d = date.fromisoformat(filed)
        if not isinstance(accn, str) or not accn.strip():
            raise ValueError('missing accession')
        if family not in latest or d > latest[family][0]:
            latest[family] = (d, {accn})
        elif d == latest[family][0]:
            latest[family][1].add(accn)
    if not latest:
        raise ValueError('no annual or quarterly filing found')
    return set().union(*(x[1] for x in latest.values()))


def contains_accessions(facts, required):
    found = set()
    for tag in facts['facts']['us-gaap'].values():
        for observations in tag.get('units', {}).values():
            for obs in observations:
                if obs.get('accn') in required:
                    found.add(obs['accn'])
        if found == required:
            return True
    return False


def refresh(cache, cik, submissions_loader, facts_loader):
    def review(reason):
        return {'status':'NEEDS REVIEW','source':'NONE','reason':reason,'facts':None}
    try:
        key = cache.key(cik)
        required = latest_accessions(key, submissions_loader(key))
        def checked_loader(k):
            facts = facts_loader(k)
            cache.validate(k, facts)
            if not contains_accessions(facts, required):
                raise ValueError('latest filing facts not yet available')
            return facts
        result = cache.get(key, checked_loader)
        if result['status'] != 'READY':
            return review('facts refresh failed or filing not yet indexed')
        if not contains_accessions(result['facts'], required):
            result = cache.get(key, checked_loader, force=True)
        if result['status'] != 'READY' or not contains_accessions(result['facts'], required):
            return review('latest filing facts not yet available')
        return {**result, 'checked_accessions':sorted(required)}
    except Exception as exc:
        return review('submission or integrity check failed: '+type(exc).__name__)


class SecClient:
    """Sequential public SEC reads, max one request per second, no retry storm."""
    def __init__(self, agent):
        if not agent or '@' not in agent or '\n' in agent or '\r' in agent:
            raise ValueError('set SEC_RESEARCH_USER_AGENT to organization and real contact email')
        self.agent, self.last = agent, None
        self.requests = {'submissions':0, 'facts':0, 'ticker_map':0}
        self.bytes = dict.fromkeys(self.requests, 0)
        self.errors = dict.fromkeys(self.requests, 0)
        self.blocked = False
        self.consecutive_errors = 0

    def get(self, key, kind):
        key = FactsCache.key(key)
        if kind not in ('submissions','facts'):
            raise ValueError('unsupported request kind')
        path = ('submissions/CIK'+key+'.json' if kind=='submissions' else 'api/xbrl/companyfacts/CIK'+key+'.json')
        return self._json('https://data.sec.gov/'+path, kind)

    def ticker_map(self):
        return self._json('https://www.sec.gov/files/company_tickers.json', 'ticker_map')

    def _json(self, url, kind):
        if self.blocked:
            raise RuntimeError('SEC circuit breaker open')
        if self.last is not None:
            time.sleep(max(0, 1-(time.monotonic()-self.last)))
        self.last = time.monotonic()
        self.requests[kind] += 1
        try:
            with urlopen(Request(url, headers={'User-Agent':self.agent,'Accept':'application/json'}), timeout=30) as response:
                raw = response.read(64*1024*1024+1)
            self.bytes[kind] += len(raw)
            if len(raw)>64*1024*1024:
                raise ValueError('response too large')
            result = json.loads(raw)
            self.consecutive_errors = 0
            return result
        except Exception as exc:
            self.errors[kind] += 1
            self.consecutive_errors += 1
            if (isinstance(exc, HTTPError) and exc.code in (403,429)) or self.consecutive_errors>=3:
                self.blocked = True
            raise


def pilot():
    client = SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
    root = Path('.research-sec-cache'); root.mkdir(exist_ok=True)
    cache = FactsCache(root/'facts.sqlite', ttl=72*3600)
    sample = {'AAPL':320193,'MSFT':789019,'INTC':50863,'BA':12927}
    report = []
    for ticker, cik in sample.items():
        result = refresh(cache,cik,lambda k:client.get(k,'submissions'),lambda k:client.get(k,'facts'))
        report.append({'ticker':ticker, **{k:v for k,v in result.items() if k!='facts'}})
    print(json.dumps({'results':report,'requests':client.requests},indent=2))
    return all(r['status']=='READY' for r in report)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'facts.sqlite'; self.now=10000; self.calls=0
        self.cache=FactsCache(self.path,ttl=60,clock=lambda:self.now)
        self.forms=['10-K','10-Q']; self.dates=['2025-03-01','2025-06-01']; self.ids=['a','b']; self.available=['a','b']
    def submissions(self,k):
        return {'cik':int(k),'filings':{'recent':{'form':self.forms,'filingDate':self.dates,'accessionNumber':self.ids}}}
    def facts(self,k):
        self.calls+=1
        return {'cik':int(k),'facts':{'us-gaap':{'Test':{'units':{'USD':[{'accn':a} for a in self.available]}}}}}
    def run_refresh(self): return refresh(self.cache,1,self.submissions,self.facts)
    def add(self, form='10-Q', filed='2025-09-01', accn='c'):
        self.forms.append(form); self.dates.append(filed); self.ids.append(accn)
    def test_no_change(self):
        self.assertEqual(self.run_refresh()['source'],'REFRESH'); self.assertEqual(self.run_refresh()['source'],'CACHE'); self.assertEqual(self.calls,1)
    def test_new_filing(self):
        self.run_refresh(); self.add(); self.available.append('c'); self.assertEqual(self.run_refresh()['source'],'REFRESH'); self.assertEqual(self.calls,2)
    def test_lag_and_retry(self):
        self.run_refresh(); self.add(); self.assertIsNone(self.run_refresh()['facts']); self.available.append('c'); self.assertEqual(self.run_refresh()['source'],'REFRESH')
    def test_amendment(self):
        self.run_refresh(); self.add('10-K/A'); self.available.append('c'); self.assertEqual(self.run_refresh()['source'],'REFRESH')
    def test_irrelevant_filing(self):
        self.run_refresh(); self.add('8-K'); self.assertEqual(self.run_refresh()['source'],'CACHE')
    def test_same_day(self):
        self.run_refresh(); self.add('10-Q/A','2025-06-01'); self.assertEqual(self.run_refresh()['status'],'NEEDS REVIEW')
    def test_submissions_failure(self):
        self.run_refresh(); r=refresh(self.cache,1,lambda k:None,self.facts); self.assertIsNone(r['facts']); self.assertEqual(self.calls,1)
    def test_expiry(self):
        self.run_refresh(); self.now+=60; self.assertEqual(self.run_refresh()['source'],'REFRESH'); self.assertEqual(self.calls,2)
    def test_persisted_cache(self):
        self.run_refresh(); self.cache=FactsCache(self.path,ttl=60,clock=lambda:self.now); self.assertEqual(self.run_refresh()['source'],'CACHE')
    def test_wrong_cik(self):
        r=refresh(self.cache,1,lambda k:self.submissions(2),self.facts); self.assertEqual(r['status'],'NEEDS REVIEW'); self.assertEqual(self.calls,0)
    def test_bad_arrays(self):
        self.ids.pop(); self.assertEqual(self.run_refresh()['status'],'NEEDS REVIEW')
    def test_missing_annual(self):
        self.available=['b']; self.assertEqual(self.run_refresh()['status'],'NEEDS REVIEW')


if __name__=='__main__':
    import sys
    if '--pilot' in sys.argv:
        raise SystemExit(0 if pilot() else 1)
    unittest.main()
