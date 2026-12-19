import logging
import math

import pytest

from biocypher import BioCypher
from biocypher._create import BioCypherEdge, BioCypherNode
from biocypher.output.in_memory import _pyg
from biocypher.output.in_memory._pyg import HAS_PYG

requires_pyg = pytest.mark.skipif(not HAS_PYG, reason="torch_geometric not available")


def _node(node_id, label, **properties):
    return BioCypherNode(node_id=node_id, node_label=label, properties=properties)


def _edge(source_id, target_id, label, relationship_id=None, **properties):
    return BioCypherEdge(
        relationship_id=relationship_id,
        source_id=source_id,
        target_id=target_id,
        relationship_label=label,
        properties=properties,
    )


@requires_pyg
@pytest.mark.parametrize("length", [4], scope="module")
def test_nodes(in_memory_pyg_kg, _get_nodes):
    in_memory_pyg_kg.add_nodes(_get_nodes)
    data = in_memory_pyg_kg.get_kg()
    mappings = in_memory_pyg_kg.mappings

    assert sorted(data.node_types) == ["microRNA", "protein"]
    assert data["protein"].num_nodes == 4
    assert data["microRNA"].num_nodes == 4
    assert mappings["node_index"]["protein"] == {"p1": 0, "p2": 1, "p3": 2, "p4": 3}
    assert mappings["node_features"]["protein"] == ["score", "taxon"]
    # x is float32, so 4/3 is not exact.
    assert data["protein"].x.flatten().tolist() == pytest.approx([4.0, 9606.0, 2.0, 9606.0, 4 / 3, 9606.0, 1.0, 9606.0])
    assert mappings["node_features"]["microRNA"] == ["taxon"]
    assert mappings["node_properties"]["protein"][0] == {"name": "StringProperty1", "genes": ["gene1", "gene2"]}


@requires_pyg
@pytest.mark.parametrize("length", [4], scope="module")
def test_nodes_gen(in_memory_pyg_kg, _get_nodes):
    def node_gen():
        for node in _get_nodes:
            yield node

    in_memory_pyg_kg.add_nodes(node_gen())
    data = in_memory_pyg_kg.get_kg()
    assert data["protein"].num_nodes == 4


@requires_pyg
@pytest.mark.parametrize("length", [4], scope="module")
def test_duplicates(in_memory_pyg_kg, _get_nodes):
    in_memory_pyg_kg.add_nodes(_get_nodes + _get_nodes)
    data = in_memory_pyg_kg.get_kg()
    assert data["protein"].num_nodes == 4


@requires_pyg
@pytest.mark.parametrize("length", [8], scope="module")
def test_two_step_add(in_memory_pyg_kg, _get_nodes):
    in_memory_pyg_kg.add_nodes(_get_nodes[:4])
    in_memory_pyg_kg.add_nodes(_get_nodes[4:])
    data = in_memory_pyg_kg.get_kg()
    assert data["protein"].num_nodes == 8
    assert data["microRNA"].num_nodes == 8


@requires_pyg
@pytest.mark.parametrize("length", [4], scope="module")
def test_edges(caplog, in_memory_pyg_kg, _get_nodes, _get_edges):
    in_memory_pyg_kg.add_nodes(_get_nodes)
    with caplog.at_level(logging.WARNING):
        in_memory_pyg_kg.add_edges(_get_edges)
        data = in_memory_pyg_kg.get_kg()
    mappings = in_memory_pyg_kg.mappings

    # p0 and m0 are not among the nodes, so one edge of each type is dropped.
    assert sorted(data.edge_types) == [
        ("microRNA", "Is_Mutated_In", "protein"),
        ("protein", "PERTURBED_IN_DISEASE", "protein"),
    ]
    assert data["protein", "PERTURBED_IN_DISEASE", "protein"].edge_index.tolist() == [[0, 1, 2], [1, 2, 3]]
    assert data["microRNA", "Is_Mutated_In", "protein"].edge_index.tolist() == [[0, 1, 2], [1, 2, 3]]
    assert mappings["edge_ids"]["protein|PERTURBED_IN_DISEASE|protein"] == ["prel1", "prel2", "prel3"]
    assert mappings["edge_properties"]["microRNA|Is_Mutated_In|protein"][0] == {"site": "3-UTR", "confidence": 1}
    assert sum("Skipping 1" in record.message for record in caplog.records) == 2


@requires_pyg
def test_parallel_edges_are_kept(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node("a", "protein"), _node("b", "protein")])
    in_memory_pyg_kg.add_edges(
        [
            _edge("a", "b", "binds", "r1"),
            _edge("a", "b", "binds", "r2"),
            _edge("a", "b", "regulates", "r3"),
        ],
    )
    data = in_memory_pyg_kg.get_kg()

    assert data["protein", "binds", "protein"].edge_index.tolist() == [[0, 0], [1, 1]]
    assert data["protein", "regulates", "protein"].edge_index.tolist() == [[0], [1]]


@requires_pyg
def test_edges_without_id_or_properties(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node("a", "protein"), _node("b", "protein")])
    in_memory_pyg_kg.add_edges([_edge("a", "b", "binds")])
    in_memory_pyg_kg.get_kg()
    mappings = in_memory_pyg_kg.mappings

    assert mappings["edge_ids"]["protein|binds|protein"] == ["a_b"]
    # pandas gives [] for a frame without columns, which would lose the edge.
    assert mappings["edge_properties"]["protein|binds|protein"] == [{}]


@requires_pyg
def test_relation_between_several_type_pairs(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node("a", "protein"), _node("g", "gene"), _node("b", "protein")])
    in_memory_pyg_kg.add_edges([_edge("a", "b", "interacts"), _edge("g", "a", "interacts")])
    data = in_memory_pyg_kg.get_kg()

    assert sorted(data.edge_types) == [
        ("gene", "interacts", "protein"),
        ("protein", "interacts", "protein"),
    ]


@requires_pyg
def test_node_feature_types(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes(
        [
            _node("a", "protein", score=0.5, active=True, name="A"),
            _node("b", "protein", active=False, name="B"),
        ],
    )
    # None in a whole batch must not turn the column into text.
    in_memory_pyg_kg.add_nodes([_node("c", "protein", score=None, active=True, name="C")])
    data = in_memory_pyg_kg.get_kg()
    mappings = in_memory_pyg_kg.mappings

    assert mappings["node_features"]["protein"] == ["active", "score"]
    x = data["protein"].x.tolist()
    assert x[0] == [1.0, 0.5]
    assert x[1][0] == 0.0
    assert math.isnan(x[1][1])
    assert mappings["node_properties"]["protein"] == [{"name": "A"}, {"name": "B"}, {"name": "C"}]


@requires_pyg
def test_feature_order_does_not_depend_on_input_order(in_memory_pyg_kg):
    """Feature columns used to follow the property order of the first node.

    The translator appends schema properties missing from a node at the end,
    so a first node without `score` put `length` first. Two exports of the
    same data could then swap the columns of x without any error.
    """
    in_memory_pyg_kg.add_nodes(
        [
            _node("a", "protein", score=0.5, length=100),
            _node("b", "protein", length=200),
            _node("c", "gene", length=300, score=0.1),
        ],
    )
    data = in_memory_pyg_kg.get_kg()
    mappings = in_memory_pyg_kg.mappings

    assert mappings["node_features"]["protein"] == ["length", "score"]
    assert mappings["node_features"]["gene"] == ["length", "score"]
    assert data["protein"].x[0].tolist() == pytest.approx([100.0, 0.5])
    assert data["gene"].x[0].tolist() == pytest.approx([300.0, 0.1])


@requires_pyg
def test_type_names_with_dots(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node("a", "uniprot.protein"), _node("b", "uniprot.protein")])
    in_memory_pyg_kg.add_edges([_edge("a", "b", "binds")])
    data = in_memory_pyg_kg.get_kg()

    assert data.node_types == ["uniprot_protein"]
    assert data.edge_types == [("uniprot_protein", "binds", "uniprot_protein")]


@requires_pyg
def test_type_names_with_characters_to_hetero_rejects(in_memory_pyg_kg):
    """`to_hetero` fails on type names with characters such as `(`, `/` or `é`.

    It can also fail on underscores left next to each other, for instance
    after `ToUndirected` prefixes `rev_` to a relation starting with `_`.
    """
    in_memory_pyg_kg.add_nodes([_node("a", "Patient (person)"), _node("b", "T-cell")])
    in_memory_pyg_kg.add_edges([_edge("a", "b", "(Compliant) edge"), _edge("b", "a", "réseau/link")])
    data = in_memory_pyg_kg.get_kg()

    assert data.node_types == ["Patient_person", "T_cell"]
    assert sorted(data.edge_types) == [
        ("Patient_person", "Compliant_edge", "T_cell"),
        ("T_cell", "r_seau_link", "Patient_person"),
    ]


@requires_pyg
def test_integer_ids(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node(1, "gene"), _node(2, "gene")])
    in_memory_pyg_kg.add_edges([_edge(1, 2, "encodes")])
    data = in_memory_pyg_kg.get_kg()

    assert data["gene", "encodes", "gene"].edge_index.tolist() == [[0], [1]]
    assert in_memory_pyg_kg.mappings["edge_ids"]["gene|encodes|gene"] == ["1_2"]


@requires_pyg
@pytest.mark.parametrize("length", [4], scope="module")
def test_rel_as_nodes(in_memory_pyg_kg, _get_nodes, _get_rel_as_nodes):
    in_memory_pyg_kg.add_nodes(_get_nodes)
    in_memory_pyg_kg.add_nodes(_get_rel_as_nodes)
    data = in_memory_pyg_kg.get_kg()

    assert data["post_translational_interaction"].num_nodes == 4
    assert ("post_translational_interaction", "IS_SOURCE_OF", "protein") in data.edge_types
    assert ("post_translational_interaction", "IS_TARGET_OF", "protein") in data.edge_types


@requires_pyg
def test_get_kg_after_adding_more(in_memory_pyg_kg):
    in_memory_pyg_kg.add_nodes([_node("a", "protein")])
    assert in_memory_pyg_kg.get_kg()["protein"].num_nodes == 1

    in_memory_pyg_kg.add_nodes([_node("b", "protein")])
    assert in_memory_pyg_kg.get_kg()["protein"].num_nodes == 2


@requires_pyg
def test_online_mode(tmp_path):
    from torch_geometric.data import HeteroData

    bc = BioCypher(
        dbms="pyg",
        offline=False,
        schema_config_path="biocypher/_config/test_schema_config.yaml",
        output_directory=tmp_path,
    )
    bc.add([("p1", "protein", {"score": 1.0}), ("p2", "protein", {"score": 2.0})])
    bc.add([("e1", "p1", "p2", "phosphorylation", {})])
    data = bc.get_kg()

    assert isinstance(data, HeteroData)
    assert data["protein"].num_nodes == 2
    assert data["protein", "phosphorylation", "protein"].edge_index.tolist() == [[0], [1]]


def test_missing_pyg_raises_error(monkeypatch, in_memory_pyg_kg):
    monkeypatch.setattr(_pyg, "HAS_PYG", False)
    in_memory_pyg_kg.add_nodes([_node("a", "protein")])

    with pytest.raises(ImportError, match="biocypher\\[pyg\\]"):
        in_memory_pyg_kg.get_kg()
