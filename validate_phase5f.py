"""Read-only offline validation. Only load trusted project model files."""
import argparse
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import generate_synthetic_train_ai as simulation
from benchmark_phase5a import holdout, load_model
from compare_parking_ai_models import prepare_features

ROOT = Path(__file__).resolve().parent
SEEDS = (51001, 51002, 51003)
FILES = {"Primary": "parking_model.pkl", "Synthetic": "parking_model_synthetic.pkl"}


def fresh_pairs():
    frames = []
    for seed in SEEDS:
        with patch.object(simulation, "RANDOM_SEED", seed), patch.object(simulation, "N_DAYS", 30):
            frame = simulation.generate_dataset()
        pairs = simulation.build_training_pairs(frame)
        frames.append(pairs.assign(seed=seed))
    return pd.concat(frames, ignore_index=True)


def scores(y, pred, probability):
    y, pred, probability = [np.asarray(v, dtype=float) for v in (y, pred, probability)]
    if (y.ndim != 1 or not len(y) or y.shape != pred.shape or y.shape != probability.shape
            or any(not np.all((0 <= v) & (v <= 1)) for v in (y, pred, probability))):
        raise ValueError("Expected equal nonempty vectors of finite rates in [0,1]")
    error = pred - y
    full = y >= .8
    return (np.mean(abs(error)), np.sqrt(np.mean(error**2)),
            np.mean((probability-full)**2), np.sum(full & (probability < .5)),
            np.sum(~full & (probability >= .5)))


def predict(rows, models):
    current = rows.occ_rate_now.to_numpy()
    results = {"Unchanged": (current, (current >= .8).astype(float))}
    for name, bundle in models.items():
        x = prepare_features(rows, bundle)
        results[name] = (np.clip(current + bundle["regressor"].predict(x), 0, 1),
                         bundle["classifier"].predict_proba(x)[:, 1])
    return results


def report(title, rows, models, four_bay=True, detailed=False):
    y = rows.target_occ_next.to_numpy()
    estimates = predict(rows, models)
    factor, unit = (4, "bays") if four_bay else (100, "pp")
    print(f"\n{title} | errors in {unit} | {rows.date.min()} through {rows.date.max()}")
    print("Group | N | Full | Method | MAE | RMSE | Brier | Missed | False alarms")
    groups = {"All": np.ones(len(y), dtype=bool)}
    if detailed:
        hours = rows.hour_of_day.to_numpy()
        lo, hi = models["Primary"]["hour_bounds"]
        night = (hours < 6) | (hours >= 18)
        change = (y - rows.occ_rate_now.to_numpy()) * 4
        groups.update({"Day": ~night, "Night": night,
                       "Hour clipped": (hours < lo) | (hours > hi),
                       "Rise >=2": change >= 2, "Fall >=2": change <= -2,
                       "No change": change == 0})
        for seed in SEEDS:
            groups[str(seed)] = rows.seed.to_numpy() == seed
    for group, mask in groups.items():
        if not mask.any():
            continue
        for method, (pred, prob) in estimates.items():
            mae, rmse, brier, missed, alarms = scores(y[mask], pred[mask], prob[mask])
            print(f"{group} | {mask.sum()} | {(y[mask]>=.8).sum()} | {method} | "
                  f"{factor*mae:.4f} | {factor*rmse:.4f} | {brier:.5f} | {missed} | {alarms}")


def audit_db(path, source):
    """Independently recalculate Phase 5C's current window, without vehicle data."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT actual_bays, actual_occ_pct, matched_epoch, target_epoch, evaluation_status,
                   occupied_bays, pred_bays, prob_full_pct
            FROM ai_predictions WHERE forecast_source=? AND horizon_min=30
              AND evaluation_status IN ('MATCHED','MISSING')
            ORDER BY target_epoch DESC, pred_id DESC LIMIT 100
        """, (source,)).fetchall()
    matched = []
    for r in rows:
        if r["evaluation_status"] == "MISSING":
            if any(r[key] is not None for key in ("actual_bays", "actual_occ_pct", "matched_epoch")):
                raise ValueError("Missing result contains an observation")
            continue
        if (r["actual_bays"] not in range(5) or r["actual_occ_pct"] != 25*r["actual_bays"]
                or r["matched_epoch"] is None or r["target_epoch"] is None
                or abs(r["matched_epoch"]-r["target_epoch"]) > 30):
            raise ValueError("Invalid matched count, percentage or timestamp")
        matched.append(r)
    print(f"{source}: {len(matched)} matched, {len(rows)-len(matched)} missing")
    if not matched:
        print("No matched results yet. No accuracy estimate.")
        return
    y, pred, prob, baseline = (np.array([r[key] for r in matched])/scale for key, scale in
                              (("actual_bays",4), ("pred_bays",4), ("prob_full_pct",100), ("occupied_bays",4)))
    mae, rmse, brier, _, _ = scores(y, pred, prob)
    print(f"MAE {4*mae:.3f} bays | baseline MAE {4*np.mean(abs(y-baseline)):.3f} bays | "
          f"RMSE {4*rmse:.3f} bays | Brier {brier:.5f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Check saved evaluation rows only, read-only")
    parser.add_argument("--source", choices=("simulation","serial"), default="simulation")
    args = parser.parse_args()
    if args.db:
        audit_db(args.db, args.source)
        return
    paths = {name: ROOT / file for name, file in FILES.items()}

    def digests():
        return {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in paths.items()}

    before = digests()
    models = {key: load_model(path) for key, path in paths.items()}
    for name, model in models.items():
        print(name, before[name], "hour limits", model["hour_bounds"], "change limits", model["change_bounds"])
    report("Historical holdout", holdout(ROOT/"dataset.csv", models["Primary"]), models, four_bay=False)
    report("Synthetic holdout", holdout(ROOT/"synthetic_parking_4bay.csv", models["Synthetic"]), models)
    report("Fresh simulation only", fresh_pairs(), models, detailed=True)
    if before != digests():
        raise RuntimeError("Model files changed during validation")
    print("Both model digests unchanged.")


if __name__ == "__main__":
    main()
