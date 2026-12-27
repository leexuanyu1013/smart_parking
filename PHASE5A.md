# Phase 5A — 30-minute parking benchmark

Persistence carries current occupancy forward. Positive = occupancy >=80% at the target, decision threshold = 50%. MAE and RMSE use percentage points (pp). Lower Brier is better. Only the model native to each dataset is checked against its split metadata. Both models use runtime feature bounds. These are offline pairs, not live arrival extrapolation. Synthetic outcomes do not establish real-site accuracy. Historical sites have different capacities. No model is fitted or written.

- Primary: hours [8.33, 16.07], change [-0.0649, 0.169], SHA256 1f49ab57e23925e066906f037fea29e05d30f991f596b3c421794ce3bd6c992c
- Synthetic: hours [0.0, 23.5], change [-0.25, 0.5], SHA256 0d53e85ceb8137dd03efa4c326f2379eb75f8e86eff6a5acd0ee20c2268bd0ad

## synthetic_parking_4bay.csv | 2026-04-07 to 2026-04-30 | 11510 pairs, 786 positives

Model | MAE pp | RMSE pp | R2 | Accuracy % | Precision % | Recall % | F1 | Brier
---|---:|---:|---:|---:|---:|---:|---:|---:
Persistence | 7.231 | 14.603 | 0.7730 | 95.81 | 69.34 | 69.34 | 0.6934 | 0.0419
Primary | 9.587 | 15.522 | 0.7435 | 92.44 | 46.76 | 77.10 | 0.5821 | 0.0558
Synthetic | 9.345 | 13.853 | 0.7957 | 89.59 | 38.05 | 83.46 | 0.5227 | 0.0678

Current occupancy or hour | N | MAE pp Persistence | MAE pp Primary | MAE pp Synthetic
---|---:|---:|---:|---:
06:00–18:00 | 5760 | 8.242 | 10.470 | 10.469
Other hours | 5750 | 6.217 | 8.702 | 8.220
0–<25% | 2857 | 4.008 | 5.188 | 5.878
25–<50% | 3012 | 7.553 | 10.617 | 9.599
50–<75% | 2846 | 8.679 | 11.462 | 10.847
75–<100% | 2009 | 8.673 | 11.811 | 10.899
100% | 786 | 8.779 | 9.154 | 11.568

Calibration (left-inclusive bins, last includes 1)

Model | Probability bin | N | Mean probability % | Observed positive %
---|---|---:|---:|---:
Persistence | 0–20% | 10724 | 0.00 | 2.25
Persistence | 80–100% | 786 | 100.00 | 69.34
Primary | 0–20% | 10087 | 1.27 | 1.61
Primary | 20–40% | 76 | 26.06 | 18.42
Primary | 40–60% | 114 | 49.07 | 14.04
Primary | 60–80% | 393 | 71.39 | 18.83
Primary | 80–100% | 840 | 95.17 | 61.90
Synthetic | 0–20% | 8661 | 0.77 | 0.55
Synthetic | 20–40% | 765 | 28.74 | 6.27
Synthetic | 40–60% | 762 | 50.20 | 9.19
Synthetic | 60–80% | 522 | 68.51 | 17.62
Synthetic | 80–100% | 800 | 95.25 | 66.00

## dataset.csv | 2016-12-05 to 2016-12-19 | 6021 pairs, 1369 positives

Model | MAE pp | RMSE pp | R2 | Accuracy % | Precision % | Recall % | F1 | Brier
---|---:|---:|---:|---:|---:|---:|---:|---:
Persistence | 3.651 | 5.214 | 0.9601 | 95.45 | 91.01 | 88.75 | 0.8987 | 0.0455
Primary | 1.372 | 1.994 | 0.9942 | 98.17 | 94.55 | 97.59 | 0.9605 | 0.0136
Synthetic | 4.789 | 6.214 | 0.9433 | 83.81 | 60.41 | 83.49 | 0.7010 | 0.0977

Current occupancy or hour | N | MAE pp Persistence | MAE pp Primary | MAE pp Synthetic
---|---:|---:|---:|---:
06:00–18:00 | 6021 | 3.651 | 1.372 | 4.789
0–<25% | 1067 | 3.055 | 1.226 | 5.795
25–<50% | 1583 | 4.143 | 1.378 | 4.471
50–<75% | 1654 | 4.427 | 1.451 | 4.048
75–<100% | 1539 | 3.102 | 1.450 | 5.062
100% | 178 | 0.372 | 0.771 | 6.110

Calibration (left-inclusive bins, last includes 1)

Model | Probability bin | N | Mean probability % | Observed positive %
---|---|---:|---:|---:
Persistence | 0–20% | 4686 | 0.00 | 3.29
Persistence | 80–100% | 1335 | 100.00 | 91.01
Primary | 0–20% | 4481 | 0.70 | 0.20
Primary | 20–40% | 85 | 29.14 | 12.94
Primary | 40–60% | 75 | 48.74 | 29.33
Primary | 60–80% | 92 | 71.15 | 70.65
Primary | 80–100% | 1288 | 98.10 | 97.98
Synthetic | 0–20% | 2893 | 1.07 | 1.18
Synthetic | 20–40% | 844 | 29.25 | 13.63
Synthetic | 40–60% | 776 | 49.57 | 22.81
Synthetic | 60–80% | 560 | 68.45 | 27.68
Synthetic | 80–100% | 948 | 96.36 | 93.67

## Interpretation and reproduction

Run `./venv/Scripts/python.exe benchmark_phase5a.py` in PowerShell from the repository root. The benchmark prints the tables above for the trusted saved bundles. The last 20% of eligible dates per dataset form the test period. Each pair stays within one site, with 20–45 minutes of prior history and a 25–35 minute target interval. Day is 06:00 inclusive to 18:00 exclusive. Historical data has no overnight coverage in the holdout if no other-hours row appears. Percentages in calibration rows describe groups of predictions, not individual guarantees. The positive class is occupancy at the target, not any time during the interval. The 50% classifier cutoff differs from the dashboard's combined risk rules.

On simulated four-bay rows, persistence has the smallest average absolute error and best F1. The synthetic forest has the lowest RMSE and highest recall, with many false alarms. Its 80–100% probability bin averages 95.25% predicted versus 66% observed. The primary forest wins on historical Birmingham rows, but its hour range excludes evenings. Keep the deployment unchanged pending local observations. Evaluate real four-bay data separately. Do not tune thresholds on these test rows.

## Optional separate training experiment

Run `./venv/Scripts/python.exe train_candidate_5a.py --seed 20261227` for a new simulated CSV and candidate.pkl in a fresh parking-candidate-* directory under your home folder. Do not run the original training scripts in place if you want to preserve the existing models. No files in this repository are replaced by the optional script.

With that seed the isolated run generated 57,600 rows, 46,060 training pairs and 11,510 test pairs. Its own simulated holdout gave MAE 10.01 pp, RMSE 14.35 pp and F1 0.572. This different sample has 1,046 positives, so do not rank this candidate against the tables above. A different seed changes random draws within the same simulator, not the underlying assumptions. Use a fresh independent evaluation set for future model selection.
