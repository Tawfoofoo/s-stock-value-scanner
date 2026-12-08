"""Bounds on removing the V6 four-positive-FCF-years bonus from a saved V6 scan.
No inference from SEC values or guessed missing fields. Enumerate all component
point totals consistent with the published score, ROE, D/E and FCF history length.
Bounds are conservative: unspecified component combinations may be impossible.
This is a snapshot ablation, NOT a historical return or full V7 backtest.
"""
import argparse
import csv
import itertools
import json
import math
import unittest
from collections import Counter
from pathlib import Path


def number(value):
    try:
        x=float(value)
        return x if math.isfinite(x) else None
    except (TypeError,ValueError,OverflowError):
        return None


def possible_scores(row):
    s,y,roe,de=(number(row.get(k)) for k in ('Quality Score','FCF years','ROE (%)','D/E (x)'))
    if s is None or y is None or not s.is_integer() or not y.is_integer() or not 0<=s<=100 or y<3:
        return []
    a=0 if roe is None else 15 if roe>=20 else 10 if roe>=12 else 5 if roe>0 else 0
    b=0 if de is None or de<0 else 20 if de<=.5 else 14 if de<=1 else 7 if de<=2 else 0
    possible=set()
    for bonus in ((0,10) if y>=4 else (0,)):
        positivity=(15,) if bonus else (0,7) if y>=4 else (0,7,15)
        for pos in positivity:
            trend=(5,10) if pos==15 else (0,5,10)
            for t,c,r,e in itertools.product(trend,(0,6,10),(0,5,10),(0,5,10)):
                if a+b+pos+t+c+r+e+bonus==s:
                    possible.add(bonus)
    return sorted(100*(s-bonus)/90 for bonus in possible)


def classify(scores):
    if not scores: return 'inconsistent'
    if min(scores)>=70: return 'pass'
    if max(scores)<70: return 'fail'
    return 'uncertain'


def truth(x):
    if x not in ('True','False'): raise ValueError('invalid boolean column')
    return x=='True'


def audit(rows):
    groups=Counter(); value=Counter(); details=[]; seen=set(); included=0
    for row in rows:
        if truth(row['Special Review']): continue
        s=number(row['Quality Score'])
        if s is None: continue
        ticker=row['Ticker']
        if ticker in seen: raise ValueError('duplicate ticker')
        seen.add(ticker); included+=1
        old='pass' if s>=70 else 'fail'
        if truth(row['Quality Pass'])!=(old=='pass'): raise ValueError('unexpected V6 quality threshold')
        scores=possible_scores(row); status=classify(scores)
        groups[old+'->'+status]+=1
        conf=row['Valuation Confidence']
        if conf not in ('High','Medium','Low'): raise ValueError('unknown confidence')
        gate=truth(row['Value Pass']) and conf!='Low'
        if truth(row['Eligible'])!=(gate and old=='pass'): raise ValueError('unexpected V6 eligibility rule')
        if gate:
            value['old']+=int(old=='pass'); value[status]+=1
            details.append(dict(ticker=ticker,baseline=s,candidate_possible_scores=scores,status=status,old=old))
    return dict(included=included,transitions=dict(groups),value_gate=dict(value),value_details=details,
                note='Bounds only. Fixed V6 valuation/confidence, no return study or CDC changes.')


class BoundsTests(unittest.TestCase):
    def row(self,s,y=4,roe=25,de=.3):
        return {'Quality Score':str(s),'FCF years':str(y),'ROE (%)':str(roe),'D/E (x)':str(de)}
    def test_perfect(self): self.assertEqual(possible_scores(self.row(100)),[100])
    def test_no_bonus_three_years(self): self.assertEqual(possible_scores(self.row(90,3)),[100])
    def test_bonus_certain(self): self.assertEqual(possible_scores(self.row(94,de=.8)),[100*84/90])
    def test_ambiguous(self):
        scores=possible_scores(self.row(70))
        self.assertEqual(scores,[100*60/90,100*70/90]); self.assertEqual(classify(scores),'uncertain')
    def test_invalid(self): self.assertEqual(possible_scores(self.row(110)),[])
    def test_no_possible_points(self): self.assertEqual(possible_scores(self.row(1)),[])
    def test_classification(self):
        self.assertEqual([classify(x) for x in ([70],[69.9],[],[60,80])],['pass','fail','inconsistent','uncertain'])


if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('csv'); p.add_argument('--output',default='quality_ablation.json')
    args=p.parse_args()
    with open(args.csv,newline='',encoding='utf-8-sig') as f: result=audit(csv.DictReader(f))
    Path(args.output).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))
