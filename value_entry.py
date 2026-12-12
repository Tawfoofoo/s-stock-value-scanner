"""Read-only attribution for V6 alerts; never changes eligibility."""
import math
from datetime import datetime


def number(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def snapshot(rows, stamp):
    return {'stamp': stamp, 'rows': {
        str(r['Ticker']): {'p': number(r.get('Price ($)')),
                           'f': number(r.get('Fair Price ($)')),
                           'u': number(r.get('Upside (%)')),
                           'q': number(r.get('Quality Score')),
                           'c': str(r.get('Valuation Confidence', '')),
                           'cdc': str(r.get('CDC Zone', ''))}
        for r in rows}}


def describe(old, new, min_up=20, min_q=70):
    if not old or not new or any(number(r.get(k)) is None for r in (old, new) for k in ('p', 'f', 'u', 'q')):
        return 'Unknown (missing comparable snapshot)'
    if old['p'] <= 0 or new['p'] <= 0 or old.get('c') not in ('Low', 'Medium', 'High') or new.get('c') not in ('Low', 'Medium', 'High'):
        return 'Unknown (invalid comparable snapshot)'
    def eligible(r):
        return r['u'] >= min_up and r['q'] >= min_q and r['c'] in ('Medium', 'High')
    if eligible(old) or not eligible(new):
        return 'Unknown (no verified eligibility transition)'
    causes = []
    if old['u'] < min_up:
        if new['p'] < old['p'] and not math.isclose(new['p'], old['p'], rel_tol=1e-9):
            causes.append('Price Driven')
        if new['f'] > old['f'] and not math.isclose(new['f'], old['f'], rel_tol=1e-9):
            causes.append('Valuation Upgrade')
    if old['q'] < min_q or old['c'] == 'Low':
        causes.append('Fundamental/Confidence Driven')
    label = ('Mixed Driven (' + ' + '.join(causes) + ')' if len(causes) > 1 else
             causes[0] if causes else 'Unknown (unexplained transition)')
    return (f"{label}\nPrice ${old['p']:.2f} -> ${new['p']:.2f} ({(new['p']/old['p']-1)*100:+.2f}%) | "
            f"Fair ${old['f']:.2f} -> ${new['f']:.2f}\n"
            f"Upside {old['u']:.2f}% -> {new['u']:.2f}% | Quality {old['q']:g} -> {new['q']:g} | "
            f"Confidence {old['c']} -> {new['c']}")


def entry_reason(previous, current, ticker, min_up=20, min_q=70):
    try:
        before = datetime.fromisoformat(previous['stamp'])
        after = datetime.fromisoformat(current['stamp'])
        if before >= after:
            return 'Unknown (no earlier snapshot)'
        return describe(previous['rows'].get(ticker), current['rows'].get(ticker), min_up, min_q)
    except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        return 'Unknown (invalid snapshot)'
