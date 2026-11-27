# Model comparison

Which model should forecast daily demand per store × product: LightGBM or something else?
This folder answers that with a time-based backtest on the real `sales` data.

## Models tested

| Model | Why it is in the test | Loss |
|---|---|---|
| **LightGBM** | The current favourite: fast, strong on tabular data, won the M5 retail competition | Tweedie / Poisson |
| **CatBoost** | Best default handling of categorical columns (store, product, brand) and the most resistant to overfitting on small data, which matters with only ~6 weeks of history | Tweedie / Poisson |
| **XGBoost** | The other main boosting library; different tree-growing strategy and regularisation, good GPU support | Tweedie / Poisson |
| **Entity-embedding MLP** (PyTorch) | The deep-learning candidate that actually uses the GPU; learns a vector per store and product | Poisson |
| Zero, seasonal naive, weekday mean | Reference forecasts every model must beat | – |
| `ens_gbdt`, `ens_all` | Simple averages of the models above; averaging often helps | – |

Not tested here: per-series models (ARIMA, Prophet, ETS) — 5,000 series with ~85% zero days are too sparse for them; sequence networks (TFT, DeepAR, N-HiTS) — about 6 weeks of history is too short to train them well. They are worth a try on the T1 data, which has almost 4 years.

## How each model works (short version)

**All four learn a function from the same feature table** (one row = store × product × target day, built from what was known at the forecast date). The difference is how they build that function.

**Gradient boosting (LightGBM, XGBoost, CatBoost).** Build trees one after another; each new tree predicts the errors (gradients) the previous trees still make. The final prediction is the sum of all trees. With a Poisson or Tweedie loss the trees add up in log space, so predictions are always positive.

- **LightGBM**
  - *Histogram binning*: each feature is bucketed into ≤255 bins once, so finding the best split means scanning bins, not every value.
  - *Leaf-wise growth*: always splits the leaf with the largest gain, giving deep, uneven trees that fit fast (and can overfit on small data; `num_leaves` and `min_data_in_leaf` limit that).
  - *GOSS*: keeps rows with large errors and samples the rest. *EFB*: bundles features that are rarely non-zero together into one.
  - *Native categoricals*: splits a category into two groups directly, instead of one-hot encoding.
- **XGBoost**
  - *Level-wise growth* (`max_depth`): grows a whole level at a time, giving balanced trees.
  - *`hist` method*: the same binning idea as LightGBM; runs on CUDA with `device="cuda"`.
  - *Regularisation*: L1/L2 penalties on leaf values and a minimum gain per split (`gamma`) are part of the objective itself.
- **CatBoost**
  - *Oblivious (symmetric) trees*: every node at the same depth uses the same split. Trees are simple, fast to apply and hard to overfit.
  - *Ordered boosting*: each row's error is computed by a model that has not seen that row, reducing a subtle kind of overfitting.
  - *Target statistics for categoricals*: replaces a category with a running average of the target over earlier rows (in a random order), plus combinations of categories.
- **Entity-embedding MLP**
  - Each store, product, category, brand, city gets a small learned vector; similar products end up with similar vectors.
  - Numeric features are log-scaled and standardised; a few dense layers output log(expected quantity).
  - Trained with Poisson loss on the GPU, with early stopping on the validation week.

**Why Tweedie / Poisson losses.** Daily sales per store × product are counts with many zero days. A squared-error loss treats a miss of 1 on a zero day the same as on a busy day and can predict negative values. Poisson assumes the variance grows with the mean, which matches counts. Tweedie (variance power between 1 and 2) adds extra mass at zero, which matches intermittent demand.

## Backtest design (split A)

```
Oct 12 ─────────────── Nov 2 ─────── Nov 9 ─────── Nov 16 ────── Nov 23
│        history        │ validation │   test 1    │   test 2    │
                        └ pick config + trees per model
                                     └ retrain on all data before Nov 9, score Nov 9–15
                                                   └ retrain on all data before Nov 16, score Nov 16–22
```

- One forecast = the next 7 days for all 5,000 store × product pairs (local Tashkent days).
- Training rows come from daily forecast dates in the history; each sees only rows with `loaded_at` before its date, so late-arriving orders cannot leak. `tests/test_features.py` checks this.
- Every model gets the same budget: 4 configs (see `config.yaml`). Early stopping on the validation week uses each model's own loss (Poisson/Tweedie deviance), so it targets the mean.
- Metrics, computed like the T1 evaluation with zero-sale days included: WAPE = Σ|y−ŷ| / Σy, bias = (Σŷ−Σy) / Σy, WAPE per store × category × day, per store-week and per category, RMSE. Also train time, peak RAM and GPU memory.

## Two levels, and why plain WAPE misleads at the finest one

The comparison runs at two levels (both by default in `run_server.sh`):

| Level | Series | Avg units per series per day | Plain WAPE useful? |
|---|---|---|---|
| `store_product` | 25 × 200 = 5,000 | ~0.3 | No: most days are 0 |
| `store_category` | 25 × 6 = 150 | ~9 | Yes |

WAPE is smallest when you forecast the **median**. At store × product × day the median is 0, so the `zero` model scores WAPE = 1.00 and every honest forecast of the mean scores higher. The smoke run shows exactly this. So:

- configs are picked, and results sorted, by **store-cat-day WAPE** (forecasts and actuals summed to store × category × day first; `select_metric` in `config.yaml`);
- at `store_category` level that is the same as plain WAPE;
- bias and RMSE show whether a model gets the overall amount right.

The T1 data is much denser (most store × SKU days have sales), so there plain WAPE works as intended.

## Run it on the server

```bash
git clone https://github.com/DoniyorbekYuldashev/sales_retail_pipeline.git
cd sales_retail_pipeline
cp .env.example .env && nano .env          # read-only credentials of the source database
cd model_comparison
tmux new -s mc                             # so the run survives an SSH disconnect
bash run_server.sh --quick                 # smoke test, 1-2 minutes
bash run_server.sh                         # full comparison
```

`run_server.sh` creates `.venv`, installs `requirements.txt`, exports the data snapshot once (`data/snapshot/`), runs the tests, then the comparison at both levels. Options: `LEVELS=store_product`, `DEVICE=cpu`, `--models lgbm,catboost`, `--quick`.

If the server cannot reach the database, export on your laptop and copy the snapshot:

```bash
python -m mc.export_data --env-file ../.env
scp -r data/snapshot ustoz@pulse:~/suhbo/sales_retail_pipeline/model_comparison/data/
```

GPU notes:
- XGBoost, CatBoost and the MLP use the GPU when `--device gpu` (the default) and a GPU is found; otherwise they fall back to CPU and the `device` column says so.
- LightGBM stays on CPU by default (`use_gpu: false`): at ~1M rows the CPU is faster, and the PyPI GPU build needs OpenCL.
- CatBoost reserves most of the GPU memory up front, so its "GPU +MB" shows the reservation, not real use.

## Outputs (`results/<run-name>/`)

| File | Content |
|---|---|
| `summary.md` | Main table: model × validation/test WAPE, bias, time, RAM, GPU; WAPE by category; tuning grid |
| `metrics.csv` | One row per model × week |
| `tuning.csv` | Every config tried on the validation week |
| `wape_by_category.csv` | Per category |
| `predictions.parquet` | Every forecast vs actual, for error analysis |
| `run_info.json` | Versions, GPU, git commit, settings |
| `../<run-name>.log` | Console log |

Only `summary.md` can be committed (`git add results/<run-name>/summary.md`); the other files stay out of git.
