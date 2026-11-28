"""Lightweight, exact per-prediction explanations for random forests.

Implements the Saabas / "tree interpreter" decomposition: for every tree, walking the
decision path from the root, each split moves the node mean; the change is credited to
the split feature. Averaged over the forest:

    prediction == base_value + sum(contributions)

This holds exactly, needs no extra dependency (SHAP pulls in numba/llvmlite, ~100 MB),
and runs in milliseconds. The trade-off: Saabas values are not consistent the way
TreeSHAP values are (they are biased toward features split on near the root), so they
are presented as a local explanation aid, not ground truth.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import scipy.sparse as sp
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor


def _tree_contribution_matrix(tree: Any, n_features: int) -> tuple[sp.csr_matrix, float]:
    t = tree.tree_
    values = t.value[:, 0, 0]
    n_nodes = t.node_count
    parent = np.full(n_nodes, -1)
    for node in range(n_nodes):
        for child in (t.children_left[node], t.children_right[node]):
            if child != -1:
                parent[child] = node
    nodes = np.arange(1, n_nodes)  # node 0 is the root and carries the bias
    feats = t.feature[parent[nodes]]
    deltas = values[nodes] - values[parent[nodes]]
    m = sp.csr_matrix((deltas, (nodes, feats)), shape=(n_nodes, n_features))
    return m, float(values[0])


class ForestExplainer:
    """Precomputes one sparse (nodes x features) delta matrix per tree at model-load time,
    so explaining a request is just decision_path + a sparse matmul per tree."""

    def __init__(self, forest: RandomForestRegressor) -> None:
        self.forest = forest
        self.n_features = int(forest.n_features_in_)
        mats = [_tree_contribution_matrix(t, self.n_features) for t in forest.estimators_]
        self.matrices = [m for m, _ in mats]
        self.base_value = float(np.mean([r for _, r in mats]))

    def contributions(self, x_transformed: Any) -> tuple[np.ndarray, np.ndarray]:
        """Return (base_values[n], contributions[n, n_features]) for transformed inputs."""
        x = x_transformed.toarray() if sp.issparse(x_transformed) else np.asarray(x_transformed)
        x = x.astype(np.float32)
        contrib = np.zeros((x.shape[0], self.n_features))
        for est, m in zip(self.forest.estimators_, self.matrices, strict=True):
            contrib += (est.decision_path(x) @ m).toarray()
        return np.full(x.shape[0], self.base_value), contrib / len(self.matrices)


def forest_contributions(
    forest: RandomForestRegressor, x_transformed: Any
) -> tuple[np.ndarray, np.ndarray]:
    return ForestExplainer(forest).contributions(x_transformed)


def original_feature_groups(
    pre: ColumnTransformer, names: list[str] | None = None
) -> list[tuple[str, list[int]]]:
    """Map each original input column to its (possibly one-hot expanded) output columns.

    `names` maps integer column indices (numpy input) back to feature names."""
    groups: list[tuple[str, list[int]]] = []
    for name, transformer, columns in pre.transformers_:
        if name == "remainder" or transformer == "drop":
            continue
        sl = pre.output_indices_[name]
        idx = list(range(sl.start, sl.stop))
        last = transformer.steps[-1][1] if hasattr(transformer, "steps") else transformer
        categories = getattr(last, "categories_", None)
        if categories is not None:
            pos = 0
            for col, cats in zip(columns, categories, strict=True):
                groups.append((_name(col, names), idx[pos : pos + len(cats)]))
                pos += len(cats)
        else:
            for col, i in zip(columns, idx, strict=True):
                groups.append((_name(col, names), [i]))
    return groups


def _name(col: Any, names: list[str] | None) -> str:
    return names[col] if names is not None and isinstance(col, int) else str(col)


def grouped_contributions(
    contrib: np.ndarray, groups: list[tuple[str, list[int]]]
) -> list[dict[str, float]]:
    out = []
    for row in contrib:
        out.append({name: float(row[cols].sum()) for name, cols in groups})
    return out
