"""SEC annual cash-flow ingestion pilot; research only, no live trading.
The embedded Apple observations were transcribed from each original 10-K,
not downloaded from the API. The Company Facts adapter is offline-testable.
All financial values are USD; FCF = operating cash flow minus PP&E purchases.
"""
import json
import unittest
from datetime import date
from math import isfinite
from research_history import pit_annual

TAGS = {'ocf': 'NetCashProvidedByUsedInOperatingActivities',
        'capex': 'PaymentsToAcquirePropertyPlantAndEquipment',
        'net_income': 'NetIncomeLoss'}


def extract_cashflow(facts, ticker):
    """Require matched annual period, filing date, accession and USD units.
    Only 10-K/10-K/A, no fabricated missing facts or mixed filing vintages.
    Returns records and rejected groups; incomplete groups remain unmeasured.
    """
    gaap = facts['facts']['us-gaap']
    groups = {}
    for field, tag in TAGS.items():
        for obs in gaap.get(tag, {}).get('units', {}).get('USD', []):
            if obs.get('form') not in ('10-K', '10-K/A') or not obs.get('start'):
                continue
            start, end, filed = (date.fromisoformat(obs[k]) for k in ('start','end','filed'))
            if not 330 <= (end-start).days <= 400 or filed < end:
                continue
            key = (obs['start'], obs['end'], obs['filed'], obs['accn'])
            v = obs['val']
            if isinstance(v, (int,float)) and not isinstance(v,bool) and isfinite(v):
                groups.setdefault(key, {}).setdefault(field,set()).add(v)
    rows, rejected = [], []
    for (start,end,filed,accn), values in sorted(groups.items()):
        if not all(len(values.get(f,())) == 1 for f in TAGS):
            rejected.append((end,filed,accn)); continue
        r = {k: next(iter(values[k])) for k in TAGS}
        if r['capex'] < 0:
            rejected.append((end,filed,accn)); continue
        rows.append(dict(ticker=ticker,fiscal_end=end,available_on=filed,
                         source_id=accn,period_start=start,**r))
    return rows, rejected


def report(rows, ticker, asof):
    chosen = pit_annual(rows,ticker,asof,count=4,minimum=3)
    fcf = [r['ocf']-abs(r['capex']) for r in chosen]
    return dict(asof=asof, years=len(chosen), latest_fy=chosen[0]['fiscal_end'],
                fcf_usd=fcf, latest_cash_conversion=chosen[0]['ocf']/chosen[0]['net_income'] if chosen[0]['net_income']>0 else None,
                v6_fcf_history_bonus=10 if len(fcf)>=4 and min(fcf)>0 else 0)


# SEC consolidated statements of cash flows, original annual reports.
# (Fiscal end, filing date, accession suffix, OCF, PP&E purchases, NI; USD millions.)
APPLE = [('2022-09-24','2022-10-28','22-000108',122151,10708,99803),
         ('2023-09-30','2023-11-03','23-000106',110543,10959,96995),
         ('2024-09-28','2024-11-01','24-000123',118254,9447,93736),
         ('2025-09-27','2025-10-31','25-000079',111482,12715,112010)]


def apple_rows():
    return [dict(ticker='AAPL',fiscal_end=end,available_on=filed,source_id='0000320193-'+accn,
                 ocf=ocf*10**6,capex=capex*10**6,net_income=ni*10**6) for end,filed,accn,ocf,capex,ni in APPLE]


class SecTests(unittest.TestCase):
    def fixture(self):
        return {'facts':{'us-gaap':{tag:{'units':{'USD':[dict(start='2024-09-29',end='2025-09-27',filed='2025-10-31',accn='test',form='10-K',val=val)]}} for tag,val in zip(TAGS.values(),(100,20,90))}}}
    def test_matching(self):
        rows,reject=extract_cashflow(self.fixture(),'A'); self.assertEqual(rows[0]['ocf']-rows[0]['capex'],80); self.assertFalse(reject)
    def test_mixed_vintage(self):
        f=self.fixture(); f['facts']['us-gaap'][TAGS['capex']]['units']['USD'][0]['accn']='different'; self.assertFalse(extract_cashflow(f,'A')[0])
    def test_quarter(self):
        f=self.fixture(); f['facts']['us-gaap'][TAGS['capex']]['units']['USD'][0]['start']='2025-06-29'; self.assertFalse(extract_cashflow(f,'A')[0])
    def test_conflicting_fact(self):
        f=self.fixture(); a=f['facts']['us-gaap'][TAGS['ocf']]['units']['USD']; a.append(dict(a[0],val=101)); self.assertFalse(extract_cashflow(f,'A')[0])
    def test_missing_tag(self):
        f=self.fixture(); del f['facts']['us-gaap'][TAGS['capex']]; self.assertFalse(extract_cashflow(f,'A')[0])
    def test_before_filing(self):
        r=report(apple_rows(),'AAPL','2025-10-31'); self.assertEqual(r['latest_fy'],'2024-09-28'); self.assertEqual(r['v6_fcf_history_bonus'],0)
    def test_after_filing(self):
        r=report(apple_rows(),'AAPL','2025-11-01'); self.assertEqual(r['fcf_usd'],[98767000000,108807000000,99584000000,111443000000]); self.assertEqual(r['v6_fcf_history_bonus'],10)

if __name__=='__main__':
    import sys
    if '--demo' in sys.argv:
        print(json.dumps([report(apple_rows(),'AAPL',d) for d in ('2025-10-30','2025-10-31','2025-11-01')],indent=2))
    else:
        unittest.main()
