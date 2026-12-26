import json
import os
import subprocess
import sys

import pytest

from biocypher._create import BioCypherNode
from biocypher.output.in_memory._pyg import HAS_PYG

pytestmark = pytest.mark.skipif(not HAS_PYG, reason="torch_geometric not available")


def _load_graph(path):
    import torch

    from torch_geometric.data import HeteroData

    return HeteroData.from_dict(torch.load(path / "pyg_graph.pt", weights_only=True))


def _reject_nan(constant):
    msg = f"{constant} is not valid JSON."
    raise ValueError(msg)


@pytest.mark.parametrize("length", [4], scope="module")
def test_pyg_writer(bw_pyg, _get_nodes, _get_edges):
    def gen(entities):
        yield from entities

    assert bw_pyg.write_nodes(gen(_get_nodes), batch_size=1e6)
    assert bw_pyg.write_edges(gen(_get_edges), batch_size=1e6)
    bw_pyg.write_import_call()

    path = bw_pyg.output_directory
    assert sorted(os.listdir(path)) == ["import_pyg.py", "pyg_graph.pt", "pyg_mappings.json"]

    data = _load_graph(path)
    assert data["protein"].num_nodes == 4
    assert data["microRNA"].num_nodes == 4
    # p0 and m0 are not among the nodes, so one edge of each type is dropped.
    assert data["protein", "PERTURBED_IN_DISEASE", "protein"].edge_index.tolist() == [[0, 1, 2], [1, 2, 3]]
    assert data["microRNA", "Is_Mutated_In", "protein"].edge_index.tolist() == [[0, 1, 2], [1, 2, 3]]

    mappings = json.loads((path / "pyg_mappings.json").read_text(encoding="utf-8"))
    assert mappings["node_index"]["protein"]["p3"] == 2
    assert mappings["node_features"]["protein"] == ["score", "taxon"]
    assert mappings["edge_ids"]["protein|PERTURBED_IN_DISEASE|protein"] == ["prel1", "prel2", "prel3"]


@pytest.mark.parametrize("length", [8], scope="module")
def test_pyg_writer_several_batches(bw_pyg, _get_nodes):
    bw_pyg.write_nodes(_get_nodes[:8])
    bw_pyg.write_nodes(_get_nodes[8:])
    bw_pyg.write_import_call()

    data = _load_graph(bw_pyg.output_directory)
    assert data["protein"].num_nodes == 8
    assert data["microRNA"].num_nodes == 8


def test_pyg_writer_mappings_are_valid_json(bw_pyg):
    bw_pyg.write_nodes(
        [
            BioCypherNode(node_id="a", node_label="protein", properties={"name": "A"}),
            BioCypherNode(node_id="b", node_label="protein", properties={}),
        ],
    )
    bw_pyg.write_import_call()

    text = (bw_pyg.output_directory / "pyg_mappings.json").read_text(encoding="utf-8")
    mappings = json.loads(text, parse_constant=_reject_nan)
    assert mappings["node_properties"]["protein"] == [{"name": "A"}, {"name": None}]


def test_pyg_import_script(bw_pyg):
    bw_pyg.write_nodes([BioCypherNode(node_id="a", node_label="protein", properties={"score": 1.0})])
    script = bw_pyg.write_import_call()

    import_call = bw_pyg._construct_import_call()
    assert "weights_only=True" in import_call
    assert "HeteroData.from_dict" in import_call

    # The script uses relative paths, so it has to run from the output folder.
    check = "\nassert data['protein'].num_nodes == 1\nassert mappings['node_index']['protein'] == {'a': 0}\n"
    with open(script, "a", encoding="utf-8") as f:
        f.write(check)
    subprocess.run([sys.executable, script], cwd=bw_pyg.output_directory, check=True)
