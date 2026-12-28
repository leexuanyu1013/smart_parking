# Phase 5F · 30-minute forecast validation

## Decision

Keep the primary model selected for continuity. The results do not establish
a winner for the physical four-bay site. Keep the unchanged-occupancy baseline
visible alongside the AI. No model was fitted or replaced.

On the historical holdout the primary model reduced mean absolute error (MAE)
from 3.6505 to 1.3717 percentage points. These locations have different capacities.
The synthetic model had 4.7889 points of error. On the original four-bay simulation
holdout, the unchanged baseline won on MAE (0.2892 bays), followed by the synthetic
model (0.3738) and primary (0.3835).

## Fresh simulations

Three seeds each generated 30 days at 10 four-bay sites. The generator produced
43,200 observations and 43,140 usable forecast pairs. All use the same simulator
assumptions as the synthetic training data. The runs test new random draws only.
Each seed gave the same ordering for overall MAE.

| Method | MAE in bays | Day MAE | Night MAE | RMSE in bays | Brier | Missed full | False alarms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Unchanged | 0.2996 | 0.3380 | 0.2611 | 0.5949 | 0.04418 | 953 | 953 |
| Primary | 0.3930 | 0.4241 | 0.3617 | 0.6293 | 0.05957 | 715 | 2,778 |
| Synthetic | 0.3827 | 0.4228 | 0.3425 | 0.5631 | 0.07283 | 495 | 4,326 |

- Occupancy stayed the same in 31,312 pairs (72.6%). The baseline predicts these
  exactly. The synthetic model had the lowest RMSE, which penalises large errors.
- For 541 increases of at least two bays, synthetic MAE was 1.7828 bays and
  primary MAE was 1.9662. For 488 comparable decreases, errors were 1.7602 and
  2.0561. These groups are selected after the outcome and cannot guide model
  selection at prediction time. Even the synthetic model missed 142 of 149
  rapid increases ending full at the benchmark threshold.
- The primary model clips a one-bay decrease (-0.25) to -0.0649 and a one-bay
  increase (+0.25) to +0.169. Its hour limits are 8.33 to 16.07. Of the fresh
  inputs, 28,740 fell outside those hour limits. Midnight uses a morning value.
  The synthetic model covers the 00:00 to 23:30 grid. Its nighttime MAE was
  slightly better than the primary model's but remained above the baseline.
- The three scripted demos hold a single prediction fixed. A fall from three
  to zero is possible even if recent occupancy was almost stable. The inputs
  contain no future departure schedule. Demo errors illustrate scenarios only.
- For a deployment decision, collect serial observations over multiple weeks,
  including quiet and peak periods. Reserve later dates for evaluation, compare
  on identical targets, and separate warm-up, clock overrides and sensor gaps.
  Confirm the frequency of false alarms is acceptable before using alerts.

## Method and limits

The Phase 5A split metadata is checked for each native dataset. Historical pairs
permit 20–45 minutes of prior history and 25–35 minutes to the next reading.
Four-bay simulation uses exact half-hour steps. Day means 06:00 up to 18:00,
using the issue time. The groups in the detailed run overlap. Adjacent
observations are correlated. This report makes no statistical significance claim.

Each model uses its stored feature bounds. Predicted change is added to current
occupancy and clipped to 0–100%. Offline scores use unrounded results. The app
rounds displayed predictions before storage. Brier is mean squared error of the
probability of reaching at least 80% at the target, which requires four of four
bays. The baseline assigns probability 0 or 1 from the current state. Misses
and false alarms use a 50% probability cutoff for benchmarking. Dashboard risk
labels use separate rules. Lower MAE, RMSE and Brier are better.

## Reproduce in Windows PowerShell

Run from the project root with the project environment and trusted repository
model bundles. The benchmark creates synthetic observations in memory.

```powershell
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe -m unittest discover -s tests -q
.\venv\Scripts\python.exe .\validate_phase5f.py
```

For a local check, use the existing Phase 5C or later database. This command
opens SQLite read-only, checks counts, percentages and stored target offsets
within 30 seconds, then independently recalculates the admin scores for the
latest 100 resolved rows. Missing observations are excluded. It does not
reconstruct historical samples or verify individual sensors. The window can
move as more results arrive. Use --source serial only for hardware data.

```powershell
.\venv\Scripts\python.exe .\validate_phase5f.py --db .\parking.db --source simulation
```

A result with no matches gives no accuracy estimate. Leave the normal server
running for about 31 minutes to obtain a match. Accelerated replays are excluded.
No laptop database or physical sensor readings were used in the offline report.

## Recorded benchmark output

Python 3.12.16, scikit-learn 1.10.0. Seeds 51001, 51002 and 51003.
The automated suite passed 134 tests including six Phase 5F checks.

```text
Primary 1f49ab57e23925e066906f037fea29e05d30f991f596b3c421794ce3bd6c992c hour limits [8.33, 16.07] change limits [-0.0649, 0.169]
Synthetic 0d53e85ceb8137dd03efa4c326f2379eb75f8e86eff6a5acd0ee20c2268bd0ad hour limits [0.0, 23.5] change limits [-0.25, 0.5]

Historical holdout | errors in pp | 2016-12-05 through 2016-12-19
Group | N | Full | Method | MAE | RMSE | Brier | Missed | False alarms
All | 6021 | 1369 | Unchanged | 3.6505 | 5.2136 | 0.04551 | 154 | 120
All | 6021 | 1369 | Primary | 1.3717 | 1.9942 | 0.01358 | 33 | 77
All | 6021 | 1369 | Synthetic | 4.7889 | 6.2135 | 0.09770 | 226 | 749

Synthetic holdout | errors in bays | 2026-04-07 through 2026-04-30
Group | N | Full | Method | MAE | RMSE | Brier | Missed | False alarms
All | 11510 | 786 | Unchanged | 0.2892 | 0.5841 | 0.04188 | 241 | 241
All | 11510 | 786 | Primary | 0.3835 | 0.6209 | 0.05577 | 180 | 690
All | 11510 | 786 | Synthetic | 0.3738 | 0.5541 | 0.06775 | 130 | 1068

Fresh simulation only | errors in bays | 2026-01-01 through 2026-01-30
Group | N | Full | Method | MAE | RMSE | Brier | Missed | False alarms
All | 43140 | 3280 | Unchanged | 0.2996 | 0.5949 | 0.04418 | 953 | 953
All | 43140 | 3280 | Primary | 0.3930 | 0.6293 | 0.05957 | 715 | 2778
All | 43140 | 3280 | Synthetic | 0.3827 | 0.5631 | 0.07283 | 495 | 4326
Day | 21600 | 2731 | Unchanged | 0.3380 | 0.6372 | 0.06671 | 761 | 680
Day | 21600 | 2731 | Primary | 0.4241 | 0.6604 | 0.09054 | 564 | 1956
Day | 21600 | 2731 | Synthetic | 0.4228 | 0.6016 | 0.11506 | 365 | 3471
Night | 21540 | 549 | Unchanged | 0.2611 | 0.5492 | 0.02159 | 192 | 273
Night | 21540 | 549 | Primary | 0.3617 | 0.5965 | 0.02851 | 151 | 822
Night | 21540 | 549 | Synthetic | 0.3425 | 0.5218 | 0.03050 | 130 | 855
Hour clipped | 28740 | 903 | Unchanged | 0.2844 | 0.5784 | 0.02543 | 335 | 396
Hour clipped | 28740 | 903 | Primary | 0.3860 | 0.6215 | 0.03307 | 250 | 1241
Hour clipped | 28740 | 903 | Synthetic | 0.3675 | 0.5465 | 0.03877 | 200 | 1541
Rise >=2 | 541 | 149 | Unchanged | 2.0758 | 2.0944 | 0.27542 | 149 | 0
Rise >=2 | 541 | 149 | Primary | 1.9662 | 2.0014 | 0.26891 | 149 | 0
Rise >=2 | 541 | 149 | Synthetic | 1.7828 | 1.8140 | 0.22484 | 142 | 0
Fall >=2 | 488 | 0 | Unchanged | 2.0574 | 2.0715 | 0.30328 | 0 | 148
Fall >=2 | 488 | 0 | Primary | 2.0561 | 2.0834 | 0.29931 | 0 | 197
Fall >=2 | 488 | 0 | Synthetic | 1.7602 | 1.7953 | 0.33255 | 0 | 212
No change | 31312 | 2327 | Unchanged | 0.0000 | 0.0000 | 0.00000 | 0 | 0
No change | 31312 | 2327 | Primary | 0.1383 | 0.2354 | 0.02660 | 0 | 1367
No change | 31312 | 2327 | Synthetic | 0.1727 | 0.2341 | 0.04677 | 5 | 2618
51001 | 14380 | 1092 | Unchanged | 0.3007 | 0.5960 | 0.04478 | 322 | 322
51001 | 14380 | 1092 | Primary | 0.3908 | 0.6288 | 0.05913 | 233 | 918
51001 | 14380 | 1092 | Synthetic | 0.3822 | 0.5636 | 0.07136 | 158 | 1406
51002 | 14380 | 953 | Unchanged | 0.2981 | 0.5910 | 0.03922 | 282 | 282
51002 | 14380 | 953 | Primary | 0.3932 | 0.6257 | 0.05621 | 220 | 897
51002 | 14380 | 953 | Synthetic | 0.3792 | 0.5576 | 0.06964 | 143 | 1406
51003 | 14380 | 1235 | Unchanged | 0.3001 | 0.5976 | 0.04854 | 349 | 349
51003 | 14380 | 1235 | Primary | 0.3949 | 0.6334 | 0.06336 | 262 | 963
51003 | 14380 | 1235 | Synthetic | 0.3868 | 0.5682 | 0.07750 | 194 | 1514
Both model digests unchanged.
```
