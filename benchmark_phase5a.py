"""Read-only evaluation of trusted repository bundles. Run from the project root."""
from pathlib import Path
import hashlib
import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (mean_absolute_error, mean_squared_error, r2_score,
                             precision_score, recall_score, f1_score, brier_score_loss)
from compare_parking_ai_models import prepare_features, FEATURE_NAMES
from generate_synthetic_train_ai import build_training_pairs

ROOT = Path(__file__).resolve().parent


def load_model(path):
    model = joblib.load(path)
    if (model.get("schema_version") != 2 or model.get("reg_mode") != "delta"
            or model.get("features") != FEATURE_NAMES or model.get("horizon_minutes") != 30
            or model.get("full_threshold") != 0.8 or list(model["classifier"].classes_) != [0, 1]):
        raise ValueError(f"Incompatible model: {path.name}")
    return model


def holdout(path, model):
    pairs = build_training_pairs(pd.read_csv(path))
    dates = sorted(pairs.date.unique())
    cutoff = dates[int(0.8 * len(dates))]
    test = pairs[pairs.date >= cutoff]
    metrics = model["metrics"]
    if str(cutoff) != str(metrics["cutoff_date"]) or len(test) != metrics["test_rows"]:
        raise ValueError(f"Split does not match the stored training metadata for {path.name}")
    return test


def report(label, rows, predictions):
    y = rows.target_occ_next.to_numpy()
    occupied = rows.occ_rate_now.to_numpy()
    hours = rows.hour_of_day.to_numpy()
    truth = y >= .8
    print(f"\n## {label} | {rows.date.min()} to {rows.date.max()} | {len(y)} pairs, {truth.sum()} positives")
    print("\nModel | MAE pp | RMSE pp | R2 | Accuracy % | Precision % | Recall % | F1 | Brier")
    print("---|---:|---:|---:|---:|---:|---:|---:|---:")
    for name, (estimate, prob) in predictions.items():
        full = prob >= .5
        print(f"{name} | {100*mean_absolute_error(y,estimate):.3f} | "
              f"{100*np.sqrt(mean_squared_error(y,estimate)):.3f} | {r2_score(y,estimate):.4f} | "
              f"{100*np.mean(full==truth):.2f} | {100*precision_score(truth,full,zero_division=0):.2f} | "
              f"{100*recall_score(truth,full,zero_division=0):.2f} | {f1_score(truth,full,zero_division=0):.4f} | "
              f"{brier_score_loss(truth,prob):.4f}")
    print("\nCurrent occupancy or hour | N | MAE pp " + " | MAE pp ".join(predictions))
    print("---|---:" + "|---:" * len(predictions))
    day = (hours >= 6) & (hours < 18)
    groups = [("06:00–18:00", day), ("Other hours", ~day)]
    for i in range(5):
        groups.append((f"{25*i}–<{25*(i+1)}%" if i < 4 else "100%",
                       (occupied >= i/4) & (occupied < (i+1)/4)))
    for group, mask in groups:
        if mask.any():
            print(f"{group} | {mask.sum()} | " + " | ".join(
                f"{100*np.abs(y[mask]-est[mask]).mean():.3f}" for est, _ in predictions.values()))
    print("\nCalibration (left-inclusive bins, last includes 1)\n")
    print("Model | Probability bin | N | Mean probability % | Observed positive %")
    print("---|---|---:|---:|---:")
    for name, (_, prob) in predictions.items():
        for i in range(5):
            mask = np.minimum((prob*5).astype(int), 4) == i
            if mask.any():
                print(f"{name} | {20*i}–{20*i+20}% | {mask.sum()} | "
                      f"{100*prob[mask].mean():.2f} | {100*truth[mask].mean():.2f}")


def main():
    print("# Phase 5A — 30-minute parking benchmark")
    print("\nPersistence carries current occupancy forward. Positive = occupancy >=80% at the target, "
          "decision threshold = 50%. MAE and RMSE use percentage points (pp). Lower Brier is better. "
          "Only the model native to each dataset is checked against its split metadata. "
          "Both models use runtime feature bounds. These are offline pairs, not live arrival extrapolation. "
          "Synthetic outcomes do not establish real-site accuracy. Historical sites have different capacities. "
          "No model is fitted or written.\n")
    models = {}
    for name, filename in [("Primary", "parking_model.pkl"), ("Synthetic", "parking_model_synthetic.pkl")]:
        path = ROOT / filename
        m = models[name] = load_model(path)
        print(f"- {name}: hours {m['hour_bounds']}, change {m['change_bounds']}, "
              f"SHA256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    for name, filename in [("Synthetic", "synthetic_parking_4bay.csv"), ("Primary", "dataset.csv")]:
        rows = holdout(ROOT / filename, models[name])
        current = rows.occ_rate_now.to_numpy()
        preds = {"Persistence": (current, (current >= .8).astype(float))}
        for key, model in models.items():
            x = prepare_features(rows, model)
            preds[key] = (np.clip(current + model["regressor"].predict(x), 0, 1),
                          model["classifier"].predict_proba(x)[:, 1])
        report(filename, rows, preds)


if __name__ == "__main__":
    main()
