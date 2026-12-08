"""Scale the existing cache and speed pilots without changing their gates.
Use the previously fixed SEC 50-issuer sample and sector labels from pinned V6
scan/error reports. Report missing and special sectors; never silently replace
them. Frozen-input parity and independent live timing are separate evidence.
No production changes, raw statement upload or automatic promotion.
"""
import argparse
import csv
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from statistics import mean

import research_hybrid_shadow as shadow
import research_hybrid_speed as speed
from research_sec_benchmark import SAMPLE
from research_shadow_replay import REFERENCE

SPECIAL={'Financials','Real Estate','Utilities'}


def cohort(reference):
    labels={}
    for filename in ('latest_scan.csv','scan_errors.csv'):
        with (reference/'data'/filename).open(encoding='utf-8-sig',newline='') as f:
            for r in csv.DictReader(f):
                t=r['Ticker'];s=r['Sector']
                if t in labels and labels[t]!=s:
                    raise ValueError('conflicting sector labels: '+t)
                labels[t]=s
    selected={};excluded={}
    for t in SAMPLE:
        s=labels.get(t)
        if not s or s=='Unknown':
            excluded[t]='sector unavailable in pinned reference'
        elif s in SPECIAL:
            excluded[t]='production special review'
        else: selected[t]=s
    if not selected: raise ValueError('empty cohort')
    return selected,excluded


def load_report(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def inspect(selected,excluded,cold,warm,direct,hybrid):
    def by_symbol(report):
        if report['reference']!=REFERENCE: raise ValueError('reference mismatch')
        result={r['symbol']:r for r in report['rows']}
        if len(result)!=len(report['rows']) or not set(result)<=set(selected):
            raise ValueError('unexpected or duplicate ticker')
        return result
    c,w,d,h=map(by_symbol,(cold,warm,direct,hybrid))
    paired=[];timing_rows=[]
    for symbol in selected:
        x=w.get(symbol,{})
        y=d.get(symbol,{})
        z=h.get(symbol,{})
        row={'symbol':symbol,'cold_status':c.get(symbol,{}).get('status','NOT ATTEMPTED'),
             'warm_status':x.get('status','NOT ATTEMPTED'),'warm_source':x.get('source'),
             'direct_status':y.get('status','NOT ATTEMPTED'),
             'hybrid_status':z.get('status','NOT ATTEMPTED')}
        if y.get('status') in ('OK','REJECTED') and z.get('status') in ('OK','REJECTED'):
            annual_same=y.get('annual_fingerprint')==z.get('annual_fingerprint')
            dynamic_same=y.get('dynamic_fingerprint')==z.get('dynamic_fingerprint')
            if y['status']!=z['status']: diff=['evaluation_outcome']
            elif y['status']=='REJECTED':
                diff=[] if y['rejection_reason']==z['rejection_reason'] else ['rejection_reason']
            else: diff=speed.compare(y['output'],z['output'])
            row.update(annual_same=annual_same,dynamic_same=dynamic_same,differences=diff,
                independent_comparison='ANNUAL CHANGED' if not annual_same else
                'DYNAMIC DRIFT' if not dynamic_same else 'MISMATCH' if diff else 'MATCH')
            timing_rows.append((y['elapsed_seconds'],z['elapsed_seconds']))
        else: row['independent_comparison']='NOT COMPARABLE'
        paired.append(row)
    dw=direct['wall_seconds'];hw=hybrid['wall_seconds']
    frozen_matches=sum(r['warm_status']=='MATCH' for r in paired)
    frozen_mismatches=sum(r['warm_status']=='MISMATCH' for r in paired)
    counts={s:sum(r['independent_comparison']==s for r in paired) for s in
        ('MATCH','MISMATCH','ANNUAL CHANGED','DYNAMIC DRIFT','NOT COMPARABLE')}
    report={'reference':REFERENCE,'fixed_sample':len(SAMPLE),'selected':len(selected),'excluded':excluded,
        'frozen_warm_matches':frozen_matches,'frozen_warm_mismatches':frozen_mismatches,
        'frozen_warm_unresolved':len(selected)-frozen_matches-frozen_mismatches,
        'warm_cache_hits':warm['cache_hits'],'warm_live_fallback':warm['live_fallback'],
        'direct_attempted':direct['attempted'],'hybrid_attempted':hybrid['attempted'],
        'direct_wall_seconds':dw,'hybrid_wall_seconds':hw,
        'wall_savings_pct':100*(1-hw/dw) if dw>0 and direct['attempted']==hybrid['attempted']==len(selected) else None,
        'direct_annual_bundle_calls':direct['annual_bundle_calls'],'hybrid_annual_bundle_calls':hybrid['annual_bundle_calls'],
        'hybrid_sec_requests':hybrid['sec_requests'],'independent_comparison_counts':counts,
        'paired_measurable_count':len(timing_rows),
        'paired_mean_direct_seconds':mean(x[0] for x in timing_rows) if timing_rows else None,
        'paired_mean_hybrid_seconds':mean(x[1] for x in timing_rows) if timing_rows else None,
        'rows':paired,'decision':'RESEARCH ONLY',
        'note':'Same-runner scaled pilot, no cross-day persistence. Frozen parity and separate timing comparisons are distinct. No exact-match claim for dynamic drift. Wall time includes SEC checks and pacing; excludes seeding. No promotion.'}
    return report


def main():
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['cold','warm','direct','hybrid','review'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--reference-dir',type=Path,required=True)
    a=p.parse_args()
    selected,excluded=cohort(a.reference_dir)
    shadow.SAMPLE=selected;speed.SAMPLE=selected
    print(json.dumps({'selected':selected,'excluded':excluded},indent=2))
    if a.phase in ('cold','warm'):
        return shadow.pilot(a.phase,a.root,a.reference_dir)
    if a.phase in ('direct','hybrid'):
        return speed.timed(a.phase,a.root,a.reference_dir)
    r=inspect(selected,excluded,*map(load_report,('hybrid_cold.json','hybrid_warm.json','speed_direct.json','speed_hybrid.json')))
    Path('scaled_hybrid_report.json').write_text(json.dumps(r,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps({k:v for k,v in r.items() if k!='rows'},indent=2))
    # Unresolved observations never count as matched. Dynamic drift remains
    # a separate limitation rather than silently relaxing the old speed gate.
    return 0 if r['frozen_warm_matches']==len(selected) and r['warm_cache_hits']>0 and r['independent_comparison_counts']['MATCH']==len(selected) else 1


class ScaleTests(unittest.TestCase):
    def test_cohort(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'data').mkdir()
            (root/'data/latest_scan.csv').write_text('Ticker,Sector\nAAPL,Information Technology\nMSFT,Financials\n')
            (root/'data/scan_errors.csv').write_text('Ticker,Sector\nINTC,Information Technology\n')
            selected,excluded=cohort(root)
            self.assertEqual(set(selected),{'AAPL','INTC'})
            self.assertEqual(excluded['MSFT'],'production special review')
            self.assertEqual(len(selected)+len(excluded),len(SAMPLE))
    def test_drift_and_frozen(self):
        base={'reference':REFERENCE,'attempted':1,'wall_seconds':2,'annual_bundle_calls':1,
              'rows':[{'symbol':'AAPL','status':'OK','annual_fingerprint':'a','dynamic_fingerprint':'x','output':{'Quality Score':70},'elapsed_seconds':2}]}
        h={**base,'wall_seconds':1,'annual_bundle_calls':0,'sec_requests':{'submissions':1},
           'rows':[{**base['rows'][0],'dynamic_fingerprint':'y','elapsed_seconds':1}]}
        cold={'reference':REFERENCE,'rows':[{'symbol':'AAPL','status':'MATCH'}]}
        warm={**cold,'cache_hits':1,'live_fallback':0}
        r=inspect({'AAPL':'IT'},{},cold,warm,base,h)
        self.assertEqual(r['frozen_warm_matches'],1)
        self.assertEqual(r['independent_comparison_counts']['DYNAMIC DRIFT'],1)
        self.assertEqual(r['independent_comparison_counts']['MATCH'],0)
        self.assertEqual(r['wall_savings_pct'],50)


if __name__=='__main__': raise SystemExit(main())
