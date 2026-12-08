# V7 research gate and cache shadow contract — 2026-12-08

## Decisions backed by evidence
- Keep existing production quality weights, including the 10-point four-positive-FCF-years bonus.
- Keep existing FCF trend. Per-share FCF stays a separate diagnostic; no extra points.
- ROIC/ROCE and Fundamental Growth remain research only; do not substitute one definition for another or impute missing data.
- Keep HA Open CDC EMA12/26 unchanged. No alerts, main-branch changes or trades authorized by this document.

Historical bonus test: [run 47984613946](https://github.com/Tawfoofoo/s-stock-value-scanner/actions/runs/47984613946).
Uses an annual SEC score proxy, four annual years, a fixed survivor sample and frozen FCF/share-matched events. No valuation gate.
| period | matched / source events | baseline n / mean | candidate n / mean |
|---|---:|---:|---:|
| 2016–2020 | 19/401 | 12 / 3.4151% | 8 / 3.6865% |
| 2021–2025 | 51/604 | 26 / 0.0586% | 26 / 0.0586% |

70/1005 matched; current-debt missing/conflicting is the largest recorded rejection reason (467 events). Changed-event evidence is insufficient. Annual ROE and explicit debt tags are not the production vendor ratios. Do not promote on this result.

## Shadow scope and acceptance
Production reference: main commit 31c493fdfa5a30e253d515232f5587494b47bdd7.
Production engine uses yfinance: info, fast_info, cashflow, balance_sheet, income_stmt and daily OHLCV; Streamlit caches are process-local. SEC cache benchmark measured a different provider and does not establish production equivalence or scanner-wide speed.
Start with same-provider replay, not SEC substitution:
1. Freeze one live V6 input bundle and a price history at a common timestamp. Record provider, symbol, annual statement dates, and input/schema version. Keep current price/history and dynamic fields (market cap, shares, vendor ratios and price-sensitive fields) outside a long-lived annual statement cache.
2. Evaluate original V6 on the frozen inputs; round-trip the annual statements via a safe, versioned, validated cache; replay original V6 on the exact same frozen dynamic inputs. Do not persist credentials, use executable serialization, or treat missing statements as valid. Preserve numeric precision, row labels, fiscal dates and nulls.
3. Require 100% agreement in Quality Score, Value Pass, Quality Pass, Eligible, Confidence, CDC Buy/Sell/Zone/Trend and decision; numeric valuation/price fields must match within declared numerical tolerance (relative 1e-9, absolute 1e-8). Report all missing, inconsistent and error cases. No automatic promotion or production alert.
4. Compare cold/warm wall time and provider-call counts separately. Same-input replay measures serialization overhead and parity, not live cache savings. Live timing requires a separately controlled test; fresh data changes are not serialization errors.
5. Run a read-only shadow against unchanged V6 across at least 10 completed scan days, including known new filings and missing/failed provider responses. Validate invalidation and expiry; display fallback explicitly and disallow new qualifications from stale inputs. A current SEC filing check is an invalidation hint, not evidence that Yahoo has incorporated a filing.
6. Only consider a separate, explicitly reviewed main-branch deployment after successful parity, live shadow and rollback test. Never replace production's current price or CDC with stale data.

This document is a proposed engineering gate, not a completed shadow test. The Thai Scanner and GAR require separate validation; no assumption of US cache compatibility.
