"""In-memory PyTorch Geometric representation of the BioCypher KG."""

from __future__ import annotations

import re

from importlib.util import find_spec

import numpy as np

from biocypher._logger import logger
from biocypher.output.in_memory._in_memory_kg import _InMemoryKG
from biocypher.output.in_memory._pandas import PandasKG

logger.debug(f"Loading module {__name__}.")

HAS_PYG = find_spec("torch") is not None and find_spec("torch_geometric") is not None

_NODE_COLUMNS = ["node_id", "node_label", "id", "preferred_id"]
_EDGE_COLUMNS = ["relationship_id", "source_id", "target_id", "relationship_label", "_src_type", "_dst_type"]


def _safe(name: str) -> str:
    """Turn *name* into a type name that `to_hetero` accepts."""
    # to_hetero joins type names with "__" into generated code, so besides
    # characters like "." or "(", stray underscores can break it as well.
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")


def _records(df):
    """Return the rows of *df* as dicts, with missing values as None."""
    if df.columns.empty:
        # to_dict() returns [] here, which would lose the row count.
        return [{} for _ in range(len(df))]
    # json.dump would write NaN, which is not valid JSON.
    return df.astype(object).where(df.notna(), None).to_dict(orient="records")


class PygKG(_InMemoryKG):
    """Build a PyTorch Geometric `HeteroData` object from the KG.

    Node and edge types become PyG node and edge types. Numeric and boolean
    node properties form the feature matrix `x`; everything needed to map
    tensor positions back to BioCypher ids and properties is kept in
    `mappings`, filled when the graph is built.
    """

    def __init__(self, deduplicator):
        super().__init__()  # keeping in spite of ABC not having __init__
        self.deduplicator = deduplicator
        self._pd = PandasKG(
            deduplicator=self.deduplicator,
        )
        self.KG = None
        self.mappings = None

    def get_kg(self):
        if self.KG is None:
            self.KG, self.mappings = self._create_pyg_kg()
        return self.KG

    def add_nodes(self, nodes):
        self._pd.add_nodes(nodes)
        self.KG = None
        return True

    def add_edges(self, edges):
        self._pd.add_edges(edges)
        self.KG = None
        return True

    def _create_pyg_kg(self):
        if not HAS_PYG:
            msg = (
                "PyTorch Geometric not detected. "
                "Install it with 'uv add biocypher[pyg]' or 'uv add torch torch-geometric'."
            )
            raise ImportError(msg)

        import torch

        from torch_geometric.data import HeteroData

        dfs = self._pd.dfs
        node_dfs = {t: df for t, df in dfs.items() if "node_id" in df.columns}
        edge_dfs = {t: df for t, df in dfs.items() if {"source_id", "target_id"} <= set(df.columns)}

        data = HeteroData()
        node_index, node_type_of, node_features, node_props = {}, {}, {}, {}
        for node_type, df in node_dfs.items():
            key = _safe(node_type)
            # A property that is None in a whole batch leaves an object column.
            df = df.infer_objects().sort_values("node_id")
            ids = df["node_id"].tolist()
            node_index[key] = {nid: i for i, nid in enumerate(ids)}
            node_type_of.update(dict.fromkeys(ids, key))
            data[key].num_nodes = len(ids)
            props = df.drop(columns=_NODE_COLUMNS, errors="ignore")
            numeric = props.select_dtypes(["number", "bool"])
            # Column order otherwise follows the first node's properties.
            numeric = numeric[sorted(numeric.columns)]
            node_features[key] = numeric.columns.tolist()
            if not numeric.empty:
                data[key].x = torch.tensor(numeric.to_numpy(dtype="float32"))
            node_props[key] = _records(props.drop(columns=numeric.columns))

        edge_ids, edge_props = {}, {}
        for relation, df in edge_dfs.items():
            src_type = df["source_id"].map(node_type_of)
            dst_type = df["target_id"].map(node_type_of)
            orphan = src_type.isna() | dst_type.isna()
            if orphan.any():
                logger.warning(f"Skipping {int(orphan.sum())} `{relation}` edges whose nodes were not added.")
            df = df[~orphan].assign(_src_type=src_type[~orphan], _dst_type=dst_type[~orphan])
            for (st, dt), group in df.groupby(["_src_type", "_dst_type"]):
                key = (st, _safe(relation), dt)
                src = group["source_id"].map(node_index[st]).to_numpy()
                dst = group["target_id"].map(node_index[dt]).to_numpy()
                data[key].edge_index = torch.from_numpy(np.stack([src, dst])).long()
                name = "|".join(key)
                ids = group["relationship_id"].fillna(
                    group["source_id"].astype(str) + "_" + group["target_id"].astype(str),
                )
                edge_ids[name] = ids.tolist()
                edge_props[name] = _records(group.drop(columns=_EDGE_COLUMNS, errors="ignore"))

        mappings = {
            "node_index": node_index,
            "node_features": node_features,
            "node_properties": node_props,
            "edge_ids": edge_ids,
            "edge_properties": edge_props,
        }
        return data, mappings
