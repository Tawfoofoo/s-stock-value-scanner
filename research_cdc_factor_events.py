"""Exploratory CDC event study: FCF trend vs per-share FCF trend.
Fixed current-issuer convenience sample, not historical index membership.
No valuation filter, portfolio return, production score or LINE changes.
Dates and definitions are predeclared; no optimization. Uses latest visible
filing from SEC Company Facts, subject to source coverage and split caveats.
"""
import argparse
import bisect
import json
import os
import sqlite3
import time
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from statistics import mean, median
import pandas as pd
from cdc_hybrid import heikin_ashi, cdc
from research_fcf_share import measure
from research_sec_benchmark import SAMPLE, resolve
from research_filing_refresh import SecClient

START='2014-01-01'
END='2026-01-01'
PERIODS=(('development','2016-01-01','2021-01-01'),('holdout','2021-01-01','2026-01-01'))
HORIZON=20
COST=.001


def clean_prices(d):
    if d is None or d.empty: raise ValueError('empty history')
    d=d[['Open','High','Low','Close']].copy()
    d.index=pd.Index([x.date().isoformat() for x in pd.DatetimeIndex(d.index)])
    if not d.index.is_unique or not d.index.is_monotonic_increasing:
        raise ValueError('invalid price calendar')
    if not all(isfinite(float(x)) and x>0 for x in d.to_numpy().ravel()):
        raise ValueError('invalid OHLC')
    return d


def filings(facts):
    dates=set()
    for tag in ('NetCashProvidedByUsedInOperatingActivities',
                'PaymentsToAcquirePropertyPlantAndEquipment',
                'WeightedAverageNumberOfSharesOutstandingBasic'):
        for x in facts['facts']['us-gaap'].get(tag,{}).get('units',{}).get('USD' if tag!='WeightedAverageNumberOfSharesOutstandingBasic' else 'shares',[]):
            try:
                if x.get('form') not in ('10-K','10-K/A'): continue
                end,start,filed=(date.fromisoformat(x[k]) for k in ('end','start','filed'))
                if 330<=(end-start).days<=400 and filed>=end: dates.add(filed.isoformat())
            except (ValueError,KeyError,TypeError): continue
    return sorted(dates)


def events(ticker,facts,d,calendar):
    # Use common SPY session calendar for forward holding periods. Never fill
    # missing prices. Skip events whose horizon is incomplete, and count them.
    buys=cdc(heikin_ashi(d),source='Open')['buy']
    dates=filings(facts); by_vintage={}
    counts=Counter(); rows=[]
    index={day:i for i,day in enumerate(calendar)}
    for pos,day in enumerate(d.index):
        if not bool(buys.iloc[pos]): continue
        period=next((p for p in PERIODS if p[1]<=day<p[2]),None)
        if period is None: continue
        name,_,end=period
        counts[name+':signals']+=1
        i=index.get(day)
        if i is None or pos<210 or i+HORIZON+1>=len(calendar):
            counts[name+':warmup_or_horizon']+=1;continue
        future=calendar[i+1:i+HORIZON+2]
        if future[-1]>=end:
            counts[name+':boundary']+=1;continue
        # Refuse price gaps in 210-session warmup or holding window.
        required=calendar[max(0,i-209):i+HORIZON+2]
        if len(required)!=210+HORIZON+1 or not all(s in d.index for s in required):
            counts[name+':missing_prices']+=1;continue
        n=bisect.bisect_left(dates,day)
        if n==0:
            counts[name+':missing_fundamentals']+=1;continue
        vintage=dates[n-1]
        if vintage not in by_vintage:
            by_vintage[vintage]=measure(facts,(date.fromisoformat(vintage)+timedelta(days=1)).isoformat())
        m=by_vintage[vintage]
        if m['status']!='READY' or (date.fromisoformat(day)-date.fromisoformat(m['periods'][0])).days>550:
            counts[name+':missing_fundamentals']+=1;continue
        p=float(d.loc[future[0],'Open']);q=float(d.loc[future[-1],'Open'])
        old=m['old_trend_points']==10;new=m['new_trend_points']==10
        rows.append({'ticker':ticker,'signal':day,'period':name,'entry':future[0],'exit':future[-1],
                     'filing':m['filing'],'baseline':old,'candidate':new,'net_return':q/p*(1-COST)**2-1})
        counts[name+':matched']+=1
    return rows,counts


def summarize(rows):
    result={}
    for name,_,_ in PERIODS:
        sample=[r for r in rows if r['period']==name]
        groups={'all_matched':sample,'baseline':[r for r in sample if r['baseline']],
                'candidate':[r for r in sample if r['candidate']],
                'both':[r for r in sample if r['baseline'] and r['candidate']],
                'baseline_only':[r for r in sample if r['baseline'] and not r['candidate']],
                'candidate_only':[r for r in sample if r['candidate'] and not r['baseline']]}
        result[name]={}
        for group,a in groups.items():
            v=[r['net_return'] for r in a]
            result[name][group]={'events':len(v),'issuers':len({r['ticker'] for r in a}),
                'mean_return':mean(v) if v else None,'median_return':median(v) if v else None,
                'win_rate':sum(x>0 for x in v)/len(v) if v else None}
    return result


def main(db):
    import yfinance as yf
    report={'note':'Exploratory fixed-survivor event study; adjusted open prices; overlapping events; no full V6/V7, valuation gate, delisting or portfolio drawdown. Not a promotion test.',
            'start':START,'end_exclusive':END,'holding_sessions':HORIZON,'cost_per_side':COST,
            'price_provider':'yfinance','universe':list(SAMPLE),'status':'INCOMPLETE'}
    rows=[];counts=Counter();errors={}; price_ok=[]
    try:
        if not db.is_file(): raise FileNotFoundError('research cache missing')
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as conn:
            facts={str(f['cik']):f for (p,) in conn.execute('SELECT payload FROM sec_facts_v1') for f in [json.loads(p)]}
        client=SecClient(os.environ.get('SEC_RESEARCH_USER_AGENT'))
        mapping,missing=resolve(client.ticker_map(),SAMPLE)
        for t in missing: errors[t]='unmapped current ticker'
        def prices(t):
            time.sleep(1)
            return clean_prices(yf.Ticker(t).history(start=START,end=END,auto_adjust=True,raise_errors=True))
        calendar=list(prices('SPY').index)
        if len(calendar)<2500 or calendar[-1]<'2025-12-20': raise ValueError('incomplete reference calendar')
        for ticker,cik in mapping.items():
            f=facts.get(str(cik))
            if not f: errors[ticker]='no validated cached facts';continue
            try:
                d=prices(ticker)
            except Exception as exc:
                errors[ticker]='price: '+type(exc).__name__
                if 'ratelimit' in type(exc).__name__.lower():
                    report['price_blocked']=True;break
                continue
            price_ok.append(ticker)
            e,c=events(ticker,f,d,calendar);rows.extend(e);counts.update(c)
        report['status']='EXPLORATORY' if rows else 'NO MATCHED EVENTS'
    except Exception as exc:
        report['error_type']=type(exc).__name__
    report.update(price_issuers=len(price_ok),price_tickers=price_ok,errors=errors,
                  counts=dict(counts),summary=summarize(rows),events=rows)
    Path('sec_cdc_event_study.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='events'},indent=2))
    return 0 if rows and report['status']=='EXPLORATORY' else 1


class EventTests(unittest.TestCase):
    def test_summary(self):
        rows=[dict(ticker='A',period='holdout',baseline=True,candidate=False,net_return=.1),
              dict(ticker='B',period='holdout',baseline=False,candidate=True,net_return=-.1)]
        r=summarize(rows)['holdout']
        self.assertEqual(r['all_matched']['events'],2)
        self.assertEqual(r['baseline_only']['mean_return'],.1)
        self.assertEqual(r['candidate_only']['mean_return'],-.1)
        self.assertIsNone(r['both']['mean_return'])
    def test_empty(self):
        self.assertEqual(summarize([])['development']['candidate']['events'],0)
    def test_price_validation(self):
        d=pd.DataFrame({k:[1,2] for k in ('Open','High','Low','Close')},index=pd.to_datetime(['2020-01-01','2020-01-02']))
        self.assertEqual(list(clean_prices(d).index),['2020-01-01','2020-01-02'])
        d.iloc[0,0]=0;self.assertRaises(ValueError,clean_prices,d)
    def test_filing_cutoff(self):
        f={'facts':{'us-gaap':{'NetCashProvidedByUsedInOperatingActivities':{'units':{'USD':[
            dict(form='10-K',start='2023-01-01',end='2023-12-31',filed='2024-02-01'),
            dict(form='10-Q',start='2024-01-01',end='2024-03-31',filed='2024-05-01')]}}}}}
        self.assertEqual(filings(f),['2024-02-01'])
        self.assertEqual(bisect.bisect_left(filings(f),'2024-02-01'),0)
    def test_cdc_prefix(self):
        d=pd.DataFrame({k:[100+i%20 for i in range(100)] for k in ('Open','High','Low','Close')})
        full=cdc(heikin_ashi(d),source='Open')
        prefix=cdc(heikin_ashi(d.iloc[:70]),source='Open')
        self.assertEqual(full.iloc[:70]['buy'].tolist(),prefix['buy'].tolist())


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--db',default='.research-sec-cache/facts.sqlite')
    a=p.parse_args();raise SystemExit(main(Path(a.db).resolve()))
