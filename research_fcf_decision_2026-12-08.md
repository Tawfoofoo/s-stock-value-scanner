# FCF trend vs FCF per share — research decision
Date: 2026-12-08. Source: [event-study run 47983759524](https://github.com/Tawfoofoo/s-stock-value-scanner/actions/runs/47983759524), artifact 16134495144, study workflow commit 28cd40136e6e2f239df36612f8d13d513d8c61ea.

## Observed results
Fixed current-company sample (50 requested; 48 price histories with cached facts). 20-session returns net of 0.1% cost per side, next-open entry, HA Open EMA12/26 CDC. No valuation gate, CDC exits, delisting settlement, portfolio allocation or full V6/V7 comparison.

| Metric | 2016–2020 | 2021–2025 |
|---|---:|---:|
| Observed buy events | 865 | 941 |
| Matched fundamental events | 401 | 604 |
| Matched coverage | 46.36% | 64.19% |
| Baseline events | 239 | 354 |
| Candidate events | 255 | 373 |
| Baseline mean return | 1.2572% | 1.0683% |
| Candidate mean return | 1.1430% | 0.9765% |
| Candidate minus baseline, event-weighted | -0.1141 pp | -0.0918 pp |
| Candidate minus baseline, equal issuer weighting | -0.0436 pp | +0.1207 pp |
| Candidate-only events | 16 | 19 |
| Candidate-only issuers | 4 | 4 |
| Candidate-only mean return | -0.5620% | -0.7348% |
| Baseline-only events | 0 | 0 |

Independent local audit of the original artifact verified unique ticker/signal pairs and strict filing < signal < entry < exit for all 1,005 matched events. Leave-one-year-out holdout event-weighted delta changes sign if 2025 is omitted. Equal-issuer weighting is a sensitivity measure, not a tradable portfolio. Sparse changed-event sample, low fundamental coverage, dependence between events, survivorship, and unverified split comparability prevent generalization.

## Decision
Retain existing FCF trend in production. Keep FCF/share as a research/display diagnostic; do not add duplicate points or replace the current component. Evidence does not establish superiority of either metric across the market.
No production score, CDC, valuation, or LINE changes.
Do not tune thresholds on the already-observed holdout. A wider PIT universe including removed/delisted issuers and a newly reserved validation period are required before any promotion.
Next independent research: isolate the V6 four-positive-year bonus using matched PIT quality components and unchanged valuation/timing assumptions. If those inputs are not available, explicitly report coverage rather than impute them.
