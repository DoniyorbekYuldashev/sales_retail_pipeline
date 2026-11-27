from .base import BaseModel, FeatureSpec, FitInfo
from .baselines import DowMean, SeasonalNaive, ZeroForecast
from .catboost_model import CatBoostModel
from .lgbm import LGBMModel
from .mlp import MLPModel
from .xgb import XGBModel

REGISTRY: dict[str, type[BaseModel]] = {
    "zero": ZeroForecast,
    "snaive": SeasonalNaive,
    "dow_mean": DowMean,
    "lgbm": LGBMModel,
    "xgb": XGBModel,
    "catboost": CatBoostModel,
    "mlp": MLPModel,
}

ENSEMBLES = {
    "ens_gbdt": ["lgbm", "xgb", "catboost"],
    "ens_all": ["lgbm", "xgb", "catboost", "mlp"],
}

__all__ = ["REGISTRY", "ENSEMBLES", "BaseModel", "FeatureSpec", "FitInfo"]
