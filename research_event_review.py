"""Post-study robustness review; no trading decisions or promotion.
Compare event-weighted vs issuer-weighted returns and leave-one-year-out
sensitivity. Diagnostic gates are research safeguards, not significance tests.
No tuning on the holdout, no independence assumption for overlapping events.
"""
import argparse
import json
import math
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean

PERIODS={'development':('2016-01-01','2021-01-01'),'holdout':('2021-01-01','2026-01-01')}


def validate(report):
    if report.get('status')!='EXPLORATORY': raise ValueError('study not completed')
    if report.get('holding_sessions')!=20 or report.get('cost_per_side')!=.001:
        raise ValueError('study parameters differ')
    seen=set()
    for r in report['events']:
        key=(r['ticker'],r['signal'])
        if key in seen: raise ValueError('duplicate event')
        seen.add(key)
        a,b=PERIODS[r['period']]
        for field in ('filing','signal','entry','exit'): date.fromisoformat(r[field])
        if not (r['filing']<r['signal'] and a<=r['signal']<r['entry']<r['exit']<b):
            raise ValueError('invalid event timing')
        if any(type(r[k]) is not bool for k in ('baseline','candidate')):
            raise ValueError('invalid eligibility')
        if not isinstance(r['net_return'],(int,float)) or isinstance(r['net_return'],bool) or not math.isfinite(r['net_return']) or r['net_return']<=-1:
            raise ValueError('invalid return')
    for p in PERIODS:
        if report['counts'].get(p+':matched',0)!=sum(r['period']==p for r in report['events']):
            raise ValueError('matched count mismatch')


def stats(rows):
    by=defaultdict(list)
    for r in rows: by[r['ticker']].append(r['net_return'])
    values=[r['net_return'] for r in rows]
    return {'events':len(rows),'issuers':len(by),'years':len({r['signal'][:4] for r in rows}),
            'mean_event':mean(values) if values else None,
            'mean_issuer':mean(mean(v) for v in by.values()) if by else None}


def diff(rows):
    a=stats([r for r in rows if r['baseline']])
    b=stats([r for r in rows if r['candidate']])
    return {k:b[k]-a[k] if a[k] is not None and b[k] is not None else None
            for k in ('mean_event','mean_issuer')}


def review(report):
    validate(report)
    result={}
    for p in PERIODS:
        rows=[r for r in report['events'] if r['period']==p]
        only_a=stats([r for r in rows if r['baseline'] and not r['candidate']])
        only_b=stats([r for r in rows if r['candidate'] and not r['baseline']])
        years=sorted({r['signal'][:4] for r in rows})
        leave={y:diff([r for r in rows if r['signal'][:4]!=y]) for y in years}
        signal_count=report['counts'].get(p+':signals',0)
        coverage=len(rows)/signal_count if signal_count else 0
        warnings=[]
        if coverage<.8: warnings.append('less than 80% of observed signals matched')
        for label,s in [('baseline_only',only_a),('candidate_only',only_b)]:
            if s['events']<30 or s['issuers']<10 or s['years']<3:
                warnings.append(label+': sparse changed-event evidence')
        result[p]={'matched_events':len(rows),'matched_share_of_observed_signals':coverage,
                   'baseline_only':only_a,'candidate_only':only_b,'candidate_minus_baseline':diff(rows),
                   'leave_one_year_out':leave,'warnings':warnings}
    return {'periods':result,'decision':'RESEARCH ONLY',
            'note':'Exploratory thresholds: 80% coverage; each changed group 30 events, 10 issuers, 3 years. Equal issuer weighting and leave-year-out are sensitivity checks, not confidence intervals. Survivorship and missing data remain.'}


class ReviewTests(unittest.TestCase):
    def event(self,ticker='A',a=True,b=False,v=.1,year='2022'):
        return dict(ticker=ticker,period='holdout',filing=year+'-01-01',signal=year+'-03-01',
                    entry=year+'-03-02',exit=year+'-03-30',baseline=a,candidate=b,net_return=v)
    def report(self,rows):
        return dict(status='EXPLORATORY',holding_sessions=20,cost_per_side=.001,events=rows,
                    counts={'holdout:matched':len(rows),'holdout:signals':len(rows)})
    def test_difference(self):
        r=review(self.report([self.event(),self.event('B',False,True,.2)]))
        self.assertAlmostEqual(r['periods']['holdout']['candidate_minus_baseline']['mean_event'],.1)
    def test_duplicate(self):
        r=self.event();self.assertRaises(ValueError,review,self.report([r,r]))
    def test_lookahead(self):
        r=self.event();r['filing']=r['signal'];self.assertRaises(ValueError,review,self.report([r]))
    def test_sparse(self):
        r=review(self.report([self.event()]))['periods']['holdout']
        self.assertTrue(r['warnings']);self.assertIsNone(r['candidate_minus_baseline']['mean_event'])
    def test_issuer_weighting(self):
        a=[self.event('A',v=.1),self.event('A',v=.1,year='2023'),self.event('B',v=-.1)]
        self.assertAlmostEqual(stats(a)['mean_issuer'],0)
        self.assertAlmostEqual(stats(a)['mean_event'],.1/3)
    def test_mismatch(self):
        r=self.report([self.event()]);r['counts']['holdout:matched']=0
        self.assertRaises(ValueError,review,r)
    def test_incomplete(self):
        r=self.report([]);r['status']='INCOMPLETE';self.assertRaises(ValueError,review,r)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('report');p.add_argument('--output',default='event_review.json')
    a=p.parse_args();r=review(json.loads(Path(a.report).read_text(encoding='utf-8')))
    Path(a.output).write_text(json.dumps(r,indent=2),encoding='utf-8');print(json.dumps(r,indent=2))
