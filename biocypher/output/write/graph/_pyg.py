"""Module to provide the PyTorch Geometric writer class."""

from __future__ import annotations

import json

from pathlib import Path

from biocypher._logger import logger
from biocypher.output.in_memory._pyg import PygKG
from biocypher.output.write._writer import _Writer

logger.debug(f"Loading module {__name__}.")


class _PygWriter(_Writer):
    """Write the BioCypher KG as a PyTorch Geometric `HeteroData` object.

    Call `_construct_import_call` to save the graph and its mappings and
    return the Python code to load them. The graph is saved as
    `HeteroData.to_dict()`, so that it can be loaded with
    `torch.load(..., weights_only=True)`.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.in_memory_pyg_kg = PygKG(
            deduplicator=self.deduplicator,
        )

    def _construct_import_call(self) -> str:
        """Save the graph and its mappings and return the code to load them.

        Returns:
            str: Python code to load the graph and the mappings.
        """
        data = self.in_memory_pyg_kg.get_kg()
        import torch

        output_directory = Path(self.output_directory)
        logger.info(f"Writing PyG {data} to pyg_graph.pt.")
        torch.save(data.to_dict(), output_directory / "pyg_graph.pt")
        with (output_directory / "pyg_mappings.json").open("w", encoding="utf-8") as f:
            json.dump(self.in_memory_pyg_kg.mappings, f)

        import_call = "import json\n\nimport torch\n\nfrom torch_geometric.data import HeteroData\n\n"
        import_call += "data = HeteroData.from_dict(torch.load('./pyg_graph.pt', weights_only=True))\n"
        import_call += "with open('./pyg_mappings.json', encoding='utf-8') as f:\n\tmappings = json.load(f)\n"
        return import_call

    def _get_import_script_name(self) -> str:
        """Return the name of the import script."""
        return "import_pyg.py"

    def _write_node_data(self, nodes) -> bool:
        """Add nodes to the PyG graph.

        Args:
            nodes (list): List of nodes to add to the PyG graph.

        Returns:
            bool: True if the nodes were added successfully.
        """
        return self.in_memory_pyg_kg.add_nodes(nodes)

    def _write_edge_data(self, edges) -> bool:
        """Add edges to the PyG graph.

        Args:
            edges (list): List of edges to add to the PyG graph.

        Returns:
            bool: True if the edges were added successfully.
        """
        return self.in_memory_pyg_kg.add_edges(edges)
