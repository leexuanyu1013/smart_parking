"""Optional simulation experiment. Always writes to a NEW folder outside the repo."""
import argparse
from pathlib import Path
import tempfile
import joblib
import generate_synthetic_train_ai as simulation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261227)
    args = parser.parse_args()
    if args.seed < 0:
        parser.error("Use a nonnegative seed.")
    simulation.RANDOM_SEED = args.seed
    output = Path(tempfile.mkdtemp(prefix="parking-candidate-", dir=Path.home()))
    print("Simulation only. New experiment folder:", output)
    data = simulation.generate_dataset()
    data.to_csv(output / "synthetic_candidate.csv", index=False)
    model = simulation.train_models(simulation.build_training_pairs(data))
    joblib.dump(model, output / "candidate.pkl", compress=3)
    print("Synthetic rows:", len(data), "Seed:", args.seed)
    print("Candidate's own synthetic split:", model["metrics"])
    print("No deployment. Compare on common unseen data before choosing a model.")


if __name__ == "__main__":
    main()
