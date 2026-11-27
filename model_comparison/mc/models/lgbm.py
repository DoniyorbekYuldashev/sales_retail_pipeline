"""LightGBM: histogram bins, leaf-wise trees, native categorical splits."""

from __future__ import annotations

import numpy as np

from .base import BaseModel, FitInfo


class LGBMModel(BaseModel):
    name = "lgbm"

    def _params(self, gpu: bool) -> dict:
        # early stopping uses the objective's own deviance (tweedie/poisson): it targets the mean.
        # (An L1 metric would favour shrinking sparse forecasts towards 0.)
        p = {"verbosity": -1, "seed": self.seed, "num_threads": 0, **self.base, **self.params}
        if gpu:
            p["device_type"] = "gpu"
        return p

    def fit(self, train, valid=None, n_rounds=None):
        import lightgbm as lgb

        cols, cats = self.spec.columns, self.spec.cat_cols
        use_valid = valid is not None and n_rounds is None

        def _train(gpu: bool):
            dtrain = lgb.Dataset(train[cols], train["y"], categorical_feature=cats, free_raw_data=False)
            valid_sets, callbacks = [], [lgb.log_evaluation(0)]
            if use_valid:
                valid_sets = [lgb.Dataset(valid[cols], valid["y"], categorical_feature=cats, reference=dtrain)]
                callbacks.append(lgb.early_stopping(self.early_stopping, verbose=False))
            return lgb.train(self._params(gpu), dtrain, num_boost_round=n_rounds or self.max_rounds,
                             valid_sets=valid_sets, callbacks=callbacks)

        device = self.device_label()
        try:
            self.booster = _train(self.gpu_ok)
        except lgb.basic.LightGBMError as e:
            if not self.gpu_ok:
                raise
            device = f"cpu (lightgbm gpu failed: {str(e)[:60]})"
            self.booster = _train(False)
        self.best_iteration = (self.booster.best_iteration if use_valid else 0) or self.booster.current_iteration()
        return FitInfo(self.best_iteration, device, len(train))

    def predict(self, frame) -> np.ndarray:
        return self.booster.predict(frame[self.spec.columns], num_iteration=self.best_iteration)
