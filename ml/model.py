"""Model factory. Default is HistGradientBoostingClassifier — see
ml/README.md ("Model choice") for why. Swap `kind` for a different
sklearn-compatible estimator without touching train.py/evaluate.py.
"""
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression


def build_model(kind: str = "hgb", **kwargs):
    if kind == "hgb":
        defaults = dict(
            max_iter=200,
            learning_rate=0.08,
            max_depth=6,
            class_weight="balanced",
            random_state=0,
        )
        defaults.update(kwargs)
        return HistGradientBoostingClassifier(**defaults)

    if kind == "logreg":
        # sanity baseline — if this does nearly as well as "hgb", the
        # engineered features are doing all the work and the extra model
        # complexity isn't earning its keep yet.
        defaults = dict(max_iter=2000, class_weight="balanced")
        defaults.update(kwargs)
        return LogisticRegression(**defaults)

    if kind == "lightgbm":
        try:
            from lightgbm import LGBMClassifier
        except ImportError as e:
            raise ImportError(
                "kind='lightgbm' needs `pip install lightgbm` (not in "
                "ml/requirements.txt by default — see ml/README.md)"
            ) from e
        defaults = dict(n_estimators=300, class_weight="balanced", random_state=0)
        defaults.update(kwargs)
        return LGBMClassifier(**defaults)

    raise ValueError(f"unknown model kind: {kind!r}")
