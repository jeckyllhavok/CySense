#!/usr/bin/env python3
"""Apply a saved model to a new (held-out) session and report per-zone
metrics, plus a time-of-day stratified check — the same class of confound
(a model that's secretly learned time-of-day rather than occupancy) that
already fooled one classifier in this project's history before a proper
session-held-out evaluation caught it. See ml/README.md.

Usage: python3 evaluate.py model.pkl dataset.csv
"""
import argparse
import numpy as np
import pandas as pd
import joblib
from sklearn.metrics import precision_score, recall_score, confusion_matrix


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model")
    ap.add_argument("dataset")
    args = ap.parse_args()

    bundle = joblib.load(args.model)
    model, feature_names = bundle["model"], bundle["feature_names"]
    df = pd.read_csv(args.dataset)

    X = df[feature_names]
    y_true = df["label"].values
    y_pred = model.predict(X)

    print(f"=== per zone, {args.dataset} ===")
    for zone in sorted(df["zone"].unique()):
        mask = df["zone"].values == zone
        if y_true[mask].sum() == 0:
            print(f"  {zone:<14} (no positive examples in this data — can't score)")
            continue
        p = precision_score(y_true[mask], y_pred[mask], zero_division=0)
        r = recall_score(y_true[mask], y_pred[mask], zero_division=0)
        cm = confusion_matrix(y_true[mask], y_pred[mask], labels=[0, 1])
        print(f"  {zone:<14} precision={p:.2f}  recall={r:.2f}  "
              f"confusion=[[TN={cm[0,0]} FP={cm[0,1]}] [FN={cm[1,0]} TP={cm[1,1]}]]")

    if "t" in df.columns and len(df) > 20:
        print("\n=== time-stratified check (first half of session vs. second half) ===")
        print("If accuracy differs a lot between halves, the model may have "
              "partly learned time-of-day / session drift rather than occupancy —")
        print("see docs/JOURNEY.md for a prior case of exactly this confound.")
        median_t = df["t"].median()
        for half, sub in [("first half", df[df["t"] <= median_t]), ("second half", df[df["t"] > median_t])]:
            if len(sub) == 0 or sub["label"].sum() == 0:
                continue
            Xs = sub[feature_names]
            acc = (model.predict(Xs) == sub["label"].values).mean()
            print(f"  {half:<12} n={len(sub):<5} accuracy={acc:.2f}")


if __name__ == "__main__":
    main()
