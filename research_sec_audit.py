"""Offline coverage audit of public SEC facts already saved in research cache.
No network, trading, score changes or automatic tag substitutions.
"""
import json
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from collections import Counter
from contextlib import closing


def diagnose(facts, asof, extract, select):
    cik = str(facts['cik'])
    cutoff = date.fromisoformat(asof)
    rows, rejected = extract(facts, cik)
    visible = [r for r in rows if date.fromisoformat(r['available_on']) < cutoff]
    years = sorted({r['fiscal_end'] for r in visible}, reverse=True)
    recent_rejected = [list(r) for r in rejected if date.fromisoformat(r[1]) < cutoff and date.fromisoformat(r[0]).year >= cutoff.year-3]
    tags = facts['facts']['us-gaap']
    coverage = {tag: bool(tags.get(tag, {}).get('units', {}).get(unit)) for tag,unit in (
        ('NetCashProvidedByUsedInOperatingActivities','USD'),
        ('PaymentsToAcquirePropertyPlantAndEquipment','USD'),
        ('NetIncomeLoss','USD'),
        ('WeightedAverageNumberOfSharesOutstandingBasic','shares'),
        ('OperatingIncomeLoss','USD'),('StockholdersEquity','USD'))}
    result = {'cik':cik,'company':facts.get('entityName',''), 'visible_years':years[:6],
              'recent_rejected_groups':len(recent_rejected),'tag_present_any_period':coverage}
    try:
        selected = select(rows,cik,asof,count=4,minimum=3)
        result.update(status='READY',selected_years=len(selected))
    except ValueError as exc:
        result.update(status='NEEDS REVIEW',reason=str(exc))
    return result


def audit(path, asof):
    from research_sec_pilot import extract_cashflow
    from research_history import pit_annual
    if not path.is_file():
        raise FileNotFoundError('research cache not restored')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        results = [diagnose(json.loads(p),asof,extract_cashflow,pit_annual)
                   for (p,) in db.execute('SELECT payload FROM sec_facts_v1 ORDER BY cik')]
    counts = Counter(r.get('reason','READY') for r in results)
    return {'asof':asof,'cached_issuers':len(results),'coverage_counts':dict(counts),'rows':results,
            'note':'tag presence alone does not establish annual values, comparability or complete ROIC inputs'}


class AuditTests(unittest.TestCase):
    def fixture(self):
        return {'cik':1,'entityName':'Example','facts':{'us-gaap':{'OperatingIncomeLoss':{'units':{'USD':[{'val':1}]}}}}}
    def test_ready(self):
        rows=[{'fiscal_end':'2025-12-31','available_on':'2026-03-01'}]
        r=diagnose(self.fixture(),'2026-12-07',lambda *a:(rows,[]),lambda *a,**k:[1,2,3])
        self.assertEqual(r['selected_years'],3); self.assertTrue(r['tag_present_any_period']['OperatingIncomeLoss'])
    def test_reason(self):
        def fail(*a,**k): raise ValueError('insufficient consecutive fiscal years')
        r=diagnose(self.fixture(),'2026-12-07',lambda *a:([],[]),fail)
        self.assertEqual(r['reason'],'insufficient consecutive fiscal years')
    def test_future_excluded(self):
        rows=[{'fiscal_end':'2025-12-31','available_on':'2026-12-07'}]
        r=diagnose(self.fixture(),'2026-12-07',lambda *a:(rows,[]),lambda *a,**k:[])
        self.assertEqual(r['visible_years'],[])
    def test_recent_rejection(self):
        r=diagnose(self.fixture(),'2026-12-07',lambda *a:([],[('2025-12-31','2026-03-01','a'),('2020-12-31','2021-03-01','b'),('2025-12-31','2027-03-01','c')]),lambda *a,**k:[])
        self.assertEqual(r['recent_rejected_groups'],1)


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--asof',required=True); p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    args=p.parse_args()
    result=audit(Path(args.db).resolve(),args.asof)
    Path('sec_coverage_audit.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},indent=2))
    for r in result['rows']:
        if r['status']!='READY': print(r['company'],r['reason'],r['visible_years'])
