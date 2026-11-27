"""XGBoost: level-wise trees on histogram bins, strong L1/L2 regularisation, CUDA support."""

from __future__ import annotations

import os

import numpy as np

from .base import BaseModel, FitInfo


class XGBModel(BaseModel):
    name = "xgb"

    def _params(self, gpu: bool) -> dict:
        # no eval_metric: XGBoost early-stops on the objective's deviance (tweedie-nloglik / poisson-nloglik)
        p = {"tree_method": "hist", "seed": self.seed, "nthread": os.cpu_count(), **self.base, **self.params}
        p["device"] = "cuda" if gpu else "cpu"
        return p

    def fit(self, train, valid=None, n_rounds=None):
        import xgboost as xgb

        cols = self.spec.columns
        use_valid = valid is not None and n_rounds is None

        def _train(gpu: bool):
            dtrain = xgb.QuantileDMatrix(train[cols], label=train["y"], enable_categorical=True)
            evals = []
            if use_valid:
                evals = [(xgb.QuantileDMatrix(valid[cols], label=valid["y"], ref=dtrain, enable_categorical=True), "valid")]
            return xgb.train(self._params(gpu), dtrain, num_boost_round=n_rounds or self.max_rounds, evals=evals,
                             early_stopping_rounds=self.early_stopping if use_valid else None, verbose_eval=False)

        device = self.device_label()
        try:
            self.bst = _train(self.gpu_ok)
        except xgb.core.XGBoostError as e:
            if not self.gpu_ok:
                raise
            device = f"cpu (xgboost gpu failed: {str(e)[:60]})"
            self.bst = _train(False)
        best = self.bst.attr("best_iteration")
        self.best_iteration = int(best) + 1 if (use_valid and best is not None) else self.bst.num_boosted_rounds()
        self.bst.set_param({"device": "cpu"})  # predict on CPU data without device-mismatch warnings
        return FitInfo(self.best_iteration, device, len(train))

    def predict(self, frame) -> np.ndarray:
        import xgboost as xgb

        d = xgb.DMatrix(frame[self.spec.columns], enable_categorical=True)
        return self.bst.predict(d, iteration_range=(0, self.best_iteration))
