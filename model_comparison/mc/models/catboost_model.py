"""CatBoost: symmetric (oblivious) trees, ordered boosting, target statistics for categoricals."""

from __future__ import annotations

import numpy as np

from .base import BaseModel, FitInfo


class CatBoostModel(BaseModel):
    name = "catboost"

    def _X(self, frame):
        X = frame[self.spec.columns].copy()
        for c in self.spec.cat_cols:
            X[c] = X[c].astype(str)
        return X

    def _loss(self) -> str:
        return str(self.params.get("loss_function", self.base.get("loss_function", "RMSE")))

    def fit(self, train, valid=None, n_rounds=None):
        from catboost import CatBoostError, CatBoostRegressor, Pool

        cats = self.spec.cat_cols
        use_valid = valid is not None and n_rounds is None
        pool = Pool(self._X(train), train["y"].to_numpy(), cat_features=cats)
        eval_pool = Pool(self._X(valid), valid["y"].to_numpy(), cat_features=cats) if use_valid else None

        def _train(gpu: bool):
            # eval_metric = the loss itself: CatBoost computes MAE on the raw (log) scale for these losses
            kw = {"iterations": n_rounds or self.max_rounds, "random_seed": self.seed, "eval_metric": self._loss(),
                  "verbose": False, "allow_writing_files": False, "thread_count": -1, **self.base, **self.params}
            if gpu:
                kw.update(task_type="GPU", devices="0")
            if use_valid:
                kw.update(od_type="Iter", od_wait=self.early_stopping, use_best_model=True)
            m = CatBoostRegressor(**kw)
            m.fit(pool, eval_set=eval_pool)
            return m

        device = self.device_label()
        try:
            self.model = _train(self.gpu_ok)
        except CatBoostError as e:
            if not self.gpu_ok:
                raise
            device = f"cpu (catboost gpu failed: {str(e)[:60]})"
            self.model = _train(False)
        best = self.model.get_best_iteration() if use_valid else None
        self.best_iteration = best + 1 if best is not None else self.model.tree_count_
        return FitInfo(self.best_iteration, device, len(train))

    def predict(self, frame) -> np.ndarray:
        from catboost import Pool

        # Poisson/Tweedie learn log(mean); "Exponent" turns the raw score back into a quantity.
        ptype = "Exponent" if self._loss().split(":")[0] in ("Poisson", "Tweedie") else "RawFormulaVal"
        return self.model.predict(Pool(self._X(frame), cat_features=self.spec.cat_cols), prediction_type=ptype)
