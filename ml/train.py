#!/usr/bin/env python3
"""Train + evaluate the per-zone occupancy classifier.

Primary evaluation is LEAVE-ONE-SESSION-OUT cross-validation, not a random
split — see ml/README.md ("Evaluation methodology") for why a random split
already burned this project once (a time-drift confound that a random
split can't detect but a session-held-out split does).

Usage:
    python3 train.py dataset.csv -o models/model.pkl [--kind hgb]
"""
import argparse, sys
import numpy as np
import pandas as pd
import joblib
from sklearn.metrics import precision_score, recall_score, confusion_matrix

from features import FEATURE_NAMES
from model import build_model


def leave_one_session_out(df: pd.DataFrame, kind: str):
    sessions = sorted(df["session"].unique())
    if len(sessions) < 2:
        print("Only one session in the dataset — leave-one-session-out needs "
              "at least two. Falling back to a temporal 80/20 holdout on "
              "session time instead (weaker: won't catch cross-session "
              "confounds like different rooms/people/RF conditions).",
              file=sys.stderr)
        df = df.sort_values("t")
        cut = int(len(df) * 0.8)
        yield "temporal-holdout", df.iloc[:cut], df.iloc[cut:]
        return
    for held_out in sessions:
        train = df[df["session"] != held_out]
        test = df[df["session"] == held_out]
        yield held_out, train, test


def evaluate_fold(model, test_df):
    X = test_df[FEATURE_NAMES]
    y_true = test_df["label"].values
    y_pred = model.predict(X)
    results = []
    for zone in sorted(test_df["zone"].unique()):
        mask = test_df["zone"].values == zone
        if mask.sum() == 0 or y_true[mask].sum() == 0:
            continue  # nothing positive in this zone in this fold, precision/recall undefined
        p = precision_score(y_true[mask], y_pred[mask], zero_division=0)
        r = recall_score(y_true[mask], y_pred[mask], zero_division=0)
        cm = confusion_matrix(y_true[mask], y_pred[mask], labels=[0, 1])
        results.append((zone, p, r, cm))
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset", help="output of ml/dataset/build_dataset.py")
    ap.add_argument("-o", "--out", default="models/model.pkl")
    ap.add_argument("--kind", default="hgb", choices=["hgb", "logreg", "lightgbm"])
    args = ap.parse_args()

    df = pd.read_csv(args.dataset)
    print(f"{len(df)} rows, {df['session'].nunique()} session(s), "
          f"positive rate {df['label'].mean():.1%}\n")

    print("=== leave-one-session-out cross-validation ===")
    all_fold_results = []
    for held_out, train_df, test_df in leave_one_session_out(df, args.kind):
        model = build_model(args.kind)
        model.fit(train_df[FEATURE_NAMES], train_df["label"])
        fold_results = evaluate_fold(model, test_df)
        all_fold_results.extend(fold_results)
        print(f"\n-- held out: {held_out} --")
        for zone, p, r, cm in fold_results:
            print(f"  {zone:<14} precision={p:.2f}  recall={r:.2f}  "
                  f"confusion=[[TN={cm[0,0]} FP={cm[0,1]}] [FN={cm[1,0]} TP={cm[1,1]}]]")
        if not fold_results:
            print("  (no zone had both data and a positive label in this held-out session)")

    if all_fold_results:
        zones = sorted({r[0] for r in all_fold_results})
        print("\n=== summary across all folds ===")
        for zone in zones:
            ps = [r[1] for r in all_fold_results if r[0] == zone]
            rs = [r[2] for r in all_fold_results if r[0] == zone]
            print(f"  {zone:<14} mean precision={np.mean(ps):.2f}  mean recall={np.mean(rs):.2f}  (n_folds={len(ps)})")

    print("\n=== final model: trained on ALL data ===")
    final_model = build_model(args.kind)
    final_model.fit(df[FEATURE_NAMES], df["label"])
    try:
        from sklearn.inspection import permutation_importance
        imp = permutation_importance(final_model, df[FEATURE_NAMES], df["label"], n_repeats=5, random_state=0)
        order = np.argsort(imp.importances_mean)[::-1]
        print("Feature importances (permutation, higher = more predictive):")
        for i in order:
            print(f"  {FEATURE_NAMES[i]:<20} {imp.importances_mean[i]:+.4f}")
    except Exception as e:
        print(f"(feature importance skipped: {e})")

    import os
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    joblib.dump({"model": final_model, "feature_names": FEATURE_NAMES, "kind": args.kind}, args.out)
    print(f"\nsaved -> {args.out}")


if __name__ == "__main__":
    main()
