"""Compare the FCF component only; not total Quality or a historical return test."""
import csv
from collections import defaultdict
from datetime import date
from pathlib import Path
from research_quality import compare_quality


def analyze(path):
    groups = defaultdict(list)
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            if not r['source_url'].startswith('https://www.sec.gov/Archives/'):
                raise ValueError('missing SEC provenance')
            groups[r['ticker']].append(r)
    results = []
    for ticker, rows in sorted(groups.items()):
        rows.sort(key=lambda r: r['fiscal_end'], reverse=True)
        dates = [date.fromisoformat(r['fiscal_end']) for r in rows]
        if len(rows) != 4 or any(not 330 <= (a-b).days <= 400 for a,b in zip(dates, dates[1:])):
            raise ValueError(f'{ticker}: four consecutive years required')
        if len({r['snapshot_asof'] for r in rows}) != 1 or any(date.fromisoformat(r['snapshot_asof']) <= dates[0] for r in rows):
            raise ValueError(f'{ticker}: invalid snapshot')
        fcf = [int(r['ocf_usd_m'])-abs(int(r['capex_usd_m'])) for r in rows]
        def component(values):
            # Missing non-FCF inputs deliberately receive no points.
            return compare_quality(None,None,values,[],[],None)
        short, full = component(fcf[:3]), component(fcf)
        results.append(dict(ticker=ticker, fcf_2025_usd_m=fcf[0],
                            fcf_yoy_pct=round(100*(fcf[0]/fcf[1]-1),2) if fcf[1]>0 else None,
                            v6_fcf_3y=short['baseline'],v6_fcf_4y=full['baseline'],
                            raw_fcf_3y=short['baseline']-short['fcf_bonus'],
                            raw_fcf_4y=full['baseline']-full['fcf_bonus'],
                            bonus_4y=full['fcf_bonus']))
    return results


if __name__ == '__main__':
    import json
    print(json.dumps(analyze(Path(__file__).with_suffix('.csv')),indent=2))
