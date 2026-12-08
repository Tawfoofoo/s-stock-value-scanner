"""Research-only persistent cache of SEC Company Facts JSON, not prices.
No credentials or live scanner integration. TTL measures retrieval freshness,
not filing availability; PIT filtering remains the responsibility of research_history.
Use a persistent private path; SQLite on an ephemeral runner does not survive jobs.
"""
import json
import sqlite3
from contextlib import closing
import time
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path


class FactsCache:
    def __init__(self, path, ttl=86400, clock=time.time):
        if not 0 < ttl <= 7*86400:
            raise ValueError('TTL must be positive and at most seven days')
        self.path, self.ttl, self.clock = str(path), ttl, clock
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS sec_facts_v1 (cik TEXT PRIMARY KEY, fetched REAL NOT NULL, payload TEXT NOT NULL)')

    @staticmethod
    def key(cik):
        s = str(cik)
        if not s.isascii() or not s.isdecimal() or not 1 <= len(s) <= 10 or int(s) == 0:
            raise ValueError('invalid CIK')
        return s.zfill(10)

    @classmethod
    def validate(cls, cik, obj):
        if not isinstance(obj, dict) or cls.key(obj.get('cik')) != cik:
            raise ValueError('CIK mismatch')
        gaap = obj.get('facts', {}).get('us-gaap')
        if not isinstance(gaap, dict) or not gaap:
            raise ValueError('missing US GAAP facts')
        return json.dumps(obj, allow_nan=False, separators=(',', ':'))

    def get(self, cik, loader, force=False):
        """loader(canonical CIK) returns validated JSON. No stale fallback.
        Failure returns NEEDS REVIEW; old record retained for audit, not scoring.
        Concurrent callers may duplicate requests; writes remain transactional.
        """
        k = self.key(cik)
        now = self.clock()
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute('SELECT fetched,payload FROM sec_facts_v1 WHERE cik=?', (k,)).fetchone()
        if row and not force and 0 <= now-row[0] < self.ttl:
            try:
                obj = json.loads(row[1])
                self.validate(k,obj)
                return {'status':'READY','source':'CACHE','fetched_at':row[0],'facts':obj}
            except (ValueError, TypeError, AttributeError):
                pass
        try:
            obj = loader(k)
            payload = self.validate(k,obj)
            fetched = self.clock()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('INSERT INTO sec_facts_v1 VALUES (?,?,?) ON CONFLICT(cik) DO UPDATE SET fetched=excluded.fetched,payload=excluded.payload WHERE excluded.fetched >= sec_facts_v1.fetched', (k,fetched,payload))
            return {'status':'READY','source':'REFRESH','fetched_at':fetched,'facts':obj}
        except Exception as exc:
            return {'status':'NEEDS REVIEW','source':'NONE','reason':type(exc).__name__,'facts':None}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'facts.sqlite'; self.now=100000; self.calls=0
        self.cache=FactsCache(self.path,ttl=60,clock=lambda:self.now)
    def load(self,k):
        self.calls+=1
        return {'cik':int(k),'facts':{'us-gaap':{'Test':{'units':{'USD':[{'val':self.calls}]}}}}}
    def test_cold_warm(self):
        a=self.cache.get(320193,self.load); b=self.cache.get('0000320193',self.load)
        self.assertEqual((a['source'],b['source'],self.calls),('REFRESH','CACHE',1)); self.assertEqual(a['facts'],b['facts'])
    def test_new_instance(self):
        self.cache.get(1,self.load)
        self.assertEqual(FactsCache(self.path,60,lambda:self.now).get(1,self.load)['source'],'CACHE')
    def test_expiry(self):
        self.cache.get(1,self.load); self.now+=60
        self.assertEqual(self.cache.get(1,self.load)['source'],'REFRESH'); self.assertEqual(self.calls,2)
    def test_force(self):
        self.cache.get(1,self.load); self.assertEqual(self.cache.get(1,self.load,force=True)['source'],'REFRESH')
    def test_failure(self):
        self.cache.get(1,self.load); self.now+=61
        r=self.cache.get(1,lambda k:None); self.assertEqual(r['status'],'NEEDS REVIEW'); self.assertIsNone(r['facts'])
    def test_wrong_cik(self):
        self.assertEqual(self.cache.get(1,lambda k:self.load('2'))['status'],'NEEDS REVIEW')
        self.assertEqual(self.cache.get(1,self.load)['source'],'REFRESH')
    def test_empty(self):
        self.assertEqual(self.cache.get(1,lambda k:{'cik':1,'facts':{'us-gaap':{}}})['status'],'NEEDS REVIEW')
    def test_separate_keys(self):
        self.cache.get(1,self.load); self.cache.get(2,self.load); self.assertEqual(self.calls,2)
    def test_future_clock(self):
        self.cache.get(1,self.load); self.now-=1; self.assertEqual(self.cache.get(1,self.load)['source'],'REFRESH')
    def test_bad_key(self):
        self.assertRaises(ValueError,self.cache.get,'../1',self.load)
    def test_corrupted_payload(self):
        self.cache.get(1,self.load)
        with closing(sqlite3.connect(self.path)) as db, db: db.execute("UPDATE sec_facts_v1 SET payload='not json'")
        self.assertEqual(self.cache.get(1,self.load)['source'],'REFRESH')


if __name__=='__main__': unittest.main()
