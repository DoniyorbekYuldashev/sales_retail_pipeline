# Model comparison: laptop_cpu_store_category

GPU: None · torch CUDA: False · Python 3.12.10 · level: store_category · train rows per origin: {'2026-11-02': 8400, '2026-11-09': 15750, '2026-11-16': 23100}

Sorted by store-cat-day WAPE on the test weeks (lower is better). `val WAPE` is the validation week; the config
with the lowest `wape_store_cat_day` there was kept. Test weeks are scored after retraining on everything
known before each week.
`store-cat-day WAPE` and `store-week WAPE` aggregate forecasts and actuals first; on sparse series they rank
models more fairly than plain WAPE, which rewards forecasting zero. Bias > 0 means over-forecasting.
Train seconds and RAM are for the test refits.

| model | val WAPE | WAPE 11-09 | WAPE 11-16 | mean test WAPE | store-cat-day WAPE | store-week WAPE | RMSE | bias | train s | peak RAM MB | GPU +MB | device | best config |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| lgbm | 0.3789 | 0.3544 | 0.3502 | 0.3523 | 0.3523 | 0.0985 | 5.3689 | -0.0078 | 0.8 | 218.4 |  | cpu | {"objective": "poisson", "num_leaves": 31} |
| catboost | 0.3630 | 0.3731 | 0.3393 | 0.3562 | 0.3562 | 0.1030 | 5.9177 | -0.0578 | 5.9 | 186.5 |  | cpu | {"loss_function": "Tweedie:variance_power=1.3", "depth": 6} |
| ens_gbdt | 0.3670 | 0.3653 | 0.3476 | 0.3564 | 0.3564 | 0.1056 | 5.7197 | -0.0338 |  |  |  |  | {"members": ["lgbm", "xgb", "catboost"]} |
| ens_all | 0.3707 | 0.3645 | 0.3489 | 0.3567 | 0.3567 | 0.1108 | 5.5907 | -0.0166 |  |  |  |  | {"members": ["lgbm", "xgb", "catboost", "mlp"]} |
| dow_mean | 0.3951 | 0.3639 | 0.3719 | 0.3679 | 0.3679 | 0.0631 | 5.3407 | +0.0045 | 0.0 | 190.0 |  | cpu | {} |
| xgb | 0.3663 | 0.3797 | 0.3621 | 0.3709 | 0.3709 | 0.1240 | 6.1969 | -0.0358 | 1.1 | 180.5 |  | cpu | {"objective": "count:poisson", "max_depth": 6} |
| mlp | 0.4038 | 0.3897 | 0.3610 | 0.3753 | 0.3753 | 0.1426 | 5.6141 | +0.0349 | 3.4 | 303.8 |  | cpu | {"hidden": [256, 128], "lr": 0.001} |
| snaive | 0.4692 | 0.4712 | 0.4533 | 0.4623 | 0.4623 | 0.0893 | 6.9724 | -0.0068 | 0.0 | 190.0 |  | cpu | {} |
| zero | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 25.8970 | -1.0000 | 0.0 | 191.2 |  | cpu | {} |

## WAPE by category (mean of test weeks)

| model | Beauty | Clothing | Electronics | Groceries | Home Appliances | Sports |
|---|---|---|---|---|---|---|
| lgbm | 0.3784 | 0.3309 | 0.3434 | 0.4206 | 0.3135 | 0.3691 |
| catboost | 0.4008 | 0.3290 | 0.3406 | 0.4138 | 0.3405 | 0.3514 |
| ens_gbdt | 0.3844 | 0.3308 | 0.3409 | 0.4283 | 0.3288 | 0.3690 |
| ens_all | 0.3796 | 0.3300 | 0.3454 | 0.4268 | 0.3286 | 0.3721 |
| dow_mean | 0.4166 | 0.3368 | 0.3544 | 0.4319 | 0.3275 | 0.3915 |
| xgb | 0.3913 | 0.3415 | 0.3494 | 0.4535 | 0.3489 | 0.3882 |
| mlp | 0.4004 | 0.3414 | 0.3730 | 0.4277 | 0.3505 | 0.3985 |
| snaive | 0.4909 | 0.4105 | 0.4521 | 0.5699 | 0.4169 | 0.5030 |
| zero | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |

## Tuning grid (validation week)

| model | config | params | wape | wape_store_cat_day | bias | best_iteration | train_seconds | device_used |
|---|---|---|---|---|---|---|---|---|
| zero | 0 | {} | 1.0000 | 1.0000 | -1.0000 |  | 0.0 | cpu |
| snaive | 0 | {} | 0.4692 | 0.4692 | +0.0142 |  | 0.0 | cpu |
| dow_mean | 0 | {} | 0.3951 | 0.3951 | +0.0053 |  | 0.0 | cpu |
| lgbm | 0 | {"objective": "tweedie", "tweedie_variance_power": 1.3, "num_leaves": 31} | 0.3863 | 0.3863 | -0.0461 | 54 | 2.4 | cpu |
| lgbm | 1 | {"objective": "tweedie", "tweedie_variance_power": 1.3, "num_leaves": 127} | 0.3831 | 0.3831 | -0.0524 | 54 | 1.2 | cpu |
| lgbm | 2 | {"objective": "poisson", "num_leaves": 31} | 0.3789 | 0.3789 | +0.0043 | 121 | 0.6 | cpu |
| lgbm | 3 | {"objective": "poisson", "num_leaves": 127} | 0.3804 | 0.3804 | +0.0121 | 104 | 1.1 | cpu |
| xgb | 0 | {"objective": "reg:tweedie", "tweedie_variance_power": 1.3, "max_depth": 6} | 0.3717 | 0.3717 | -0.0155 | 55 | 3.1 | cpu |
| xgb | 1 | {"objective": "reg:tweedie", "tweedie_variance_power": 1.3, "max_depth": 10} | 0.3932 | 0.3932 | -0.0566 | 42 | 3.7 | cpu |
| xgb | 2 | {"objective": "count:poisson", "max_depth": 6} | 0.3663 | 0.3663 | -0.0001 | 127 | 2.8 | cpu |
| xgb | 3 | {"objective": "count:poisson", "max_depth": 10} | 0.3704 | 0.3704 | -0.0265 | 118 | 7.5 | cpu |
| catboost | 0 | {"loss_function": "Tweedie:variance_power=1.3", "depth": 6} | 0.3630 | 0.3630 | -0.0111 | 107 | 10.5 | cpu |
| catboost | 1 | {"loss_function": "Tweedie:variance_power=1.3", "depth": 8} | 0.3766 | 0.3766 | -0.0467 | 108 | 11.0 | cpu |
| catboost | 2 | {"loss_function": "Poisson", "depth": 6} | 0.3812 | 0.3812 | -0.0647 | 147 | 10.1 | cpu |
| catboost | 3 | {"loss_function": "Poisson", "depth": 8} | 0.3793 | 0.3793 | -0.0423 | 139 | 24.0 | cpu |
| mlp | 0 | {"hidden": [256, 128], "lr": 0.001} | 0.4038 | 0.4038 | +0.0702 | 13 | 8.5 | cpu |
| mlp | 1 | {"hidden": [256, 128], "lr": 0.003} | 0.4618 | 0.4618 | +0.1135 | 6 | 1.4 | cpu |
| mlp | 2 | {"hidden": [512, 256, 128], "lr": 0.001} | 0.4546 | 0.4546 | +0.1633 | 9 | 5.4 | cpu |
| mlp | 3 | {"hidden": [512, 256, 128], "lr": 0.003} | 0.4325 | 0.4325 | +0.1276 | 22 | 9.6 | cpu |

Versions: numpy 2.5.5, pandas 3.1.1, lightgbm 4.7.0, xgboost 3.4.1, catboost 1.2.10, torch 2.15.0
