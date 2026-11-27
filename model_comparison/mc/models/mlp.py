"""Entity-embedding MLP (PyTorch) with a Poisson loss: the GPU deep-learning candidate.

Each categorical value (store, product, category, ...) gets a small learned vector
("embedding"); numeric features are log-scaled and standardised; an MLP maps them to
log(expected quantity) and is trained with Poisson negative log-likelihood.
"""

from __future__ import annotations

import copy

import numpy as np

from .base import BaseModel, FitInfo


def _emb_dim(n_levels: int) -> int:
    return int(min(16, max(2, round(1.6 * n_levels ** 0.56))))


class MLPModel(BaseModel):
    name = "mlp"

    def _prep(self, frame, fit: bool = False):
        import torch

        cats = np.stack([frame[c].cat.codes.to_numpy().astype("int64") + 1 for c in self.spec.cat_cols], axis=1)
        num = np.array(frame[self.spec.num_cols], dtype="float32")
        num = np.sign(num) * np.log1p(np.abs(num))
        if fit:
            self.mu = np.nanmean(num, axis=0)
            sd = np.nanstd(num, axis=0)
            self.sd = np.where(sd < 1e-6, 1.0, sd).astype("float32")
        num = np.nan_to_num((num - self.mu) / self.sd, nan=0.0).astype("float32")
        return torch.from_numpy(cats).to(self.dev), torch.from_numpy(num).to(self.dev)

    def _build(self, train):
        import torch
        from torch import nn

        cat_sizes = [len(train[c].cat.categories) + 1 for c in self.spec.cat_cols]
        hidden = list(self.params.get("hidden", [256, 128]))
        dropout = float(self.params.get("dropout", self.base.get("dropout", 0.1)))

        class Net(nn.Module):
            def __init__(self, n_num: int):
                super().__init__()
                self.embs = nn.ModuleList([nn.Embedding(n, _emb_dim(n)) for n in cat_sizes])
                layers, width = [], sum(_emb_dim(n) for n in cat_sizes) + n_num
                for h in hidden:
                    layers += [nn.Linear(width, h), nn.BatchNorm1d(h), nn.ReLU(), nn.Dropout(dropout)]
                    width = h
                self.body = nn.Sequential(*layers)
                self.head = nn.Linear(width, 1)

            def forward(self, x_cat, x_num):
                z = torch.cat([e(x_cat[:, i]) for i, e in enumerate(self.embs)] + [x_num], dim=1)
                return self.head(self.body(z)).squeeze(1)  # log(expected quantity)

        net = Net(len(self.spec.num_cols)).to(self.dev)
        with torch.no_grad():
            net.head.bias.fill_(float(np.log(max(train["y"].mean(), 1e-6))))
        return net

    def _predict_tensor(self, x_cat, x_num, batch: int = 65536) -> np.ndarray:
        import torch

        self.net.eval()
        out = []
        with torch.no_grad():
            for i in range(0, len(x_num), batch):
                out.append(torch.exp(self.net(x_cat[i:i + batch], x_num[i:i + batch])).float().cpu().numpy())
        return np.concatenate(out)

    def fit(self, train, valid=None, n_rounds=None):
        import torch

        torch.manual_seed(self.seed)
        np.random.seed(self.seed)
        self.dev = torch.device("cuda" if self.gpu_ok and torch.cuda.is_available() else "cpu")
        device = "gpu" if self.dev.type == "cuda" else ("cpu (no CUDA)" if self.want_gpu else "cpu")

        x_cat, x_num = self._prep(train, fit=True)
        y = torch.from_numpy(np.array(train["y"], dtype="float32")).to(self.dev)
        use_valid = valid is not None and n_rounds is None
        if use_valid:
            v_cat, v_num = self._prep(valid)
            v_y = np.array(valid["y"], dtype="float64")

        self.net = self._build(train)
        opt = torch.optim.AdamW(self.net.parameters(), lr=float(self.params.get("lr", 1e-3)),
                                weight_decay=float(self.base.get("weight_decay", 1e-5)))
        loss_fn = torch.nn.PoissonNLLLoss(log_input=True)
        batch = int(self.params.get("batch_size", self.base.get("batch_size", 4096)))
        epochs = n_rounds or self.max_rounds
        gen = torch.Generator(device="cpu").manual_seed(self.seed)

        best_loss, best_epoch, best_state, bad = np.inf, epochs, None, 0
        for epoch in range(1, epochs + 1):
            self.net.train()
            perm = torch.randperm(len(y), generator=gen).to(self.dev)
            for i in range(0, len(y), batch):
                idx = perm[i:i + batch]
                if len(idx) < 2:
                    continue
                opt.zero_grad(set_to_none=True)
                loss = loss_fn(self.net(x_cat[idx], x_num[idx]), y[idx])
                loss.backward()
                opt.step()
            if use_valid:  # early stopping on Poisson deviance, like the boosting models
                p = np.clip(self._predict_tensor(v_cat, v_num).astype("float64"), 1e-9, None)
                val_loss = float(np.mean(p - v_y * np.log(p)))
                if val_loss < best_loss - 1e-7:
                    best_loss, best_epoch, best_state, bad = val_loss, epoch, copy.deepcopy(self.net.state_dict()), 0
                else:
                    bad += 1
                    if bad >= self.early_stopping:
                        break
        if use_valid and best_state is not None:
            self.net.load_state_dict(best_state)
        self.best_iteration = best_epoch if use_valid else epochs
        return FitInfo(self.best_iteration, device, len(train))

    def predict(self, frame) -> np.ndarray:
        x_cat, x_num = self._prep(frame)
        pred = self._predict_tensor(x_cat, x_num)
        if self.dev.type == "cuda":
            import torch

            torch.cuda.empty_cache()
        return pred
