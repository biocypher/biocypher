import hashlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from biocypher._create import BioCypherEdge, BioCypherNode, BioCypherRelAsNode
from biocypher.output.connect._get_connector import get_connector


def _expected_vertex_id(value: str) -> int:
    digest = hashlib.blake2b(str(value).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & ((1 << 60) - 1)


class FakeResult:
    def __init__(self, records=None, summary=None):
        self._records = records or []
        self._summary = summary or SimpleNamespace(query="ok")

    def data(self):
        return self._records

    def consume(self):
        return self._summary


class FakeTransaction:
    def __init__(self, session, metadata):
        self._session = session
        self.metadata = metadata
        self.committed = False
        self.rolled_back = False

    def run(self, query, parameters=None, **kwargs):
        return self._session._record(query, parameters, self.metadata, kwargs)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.commit()
        else:
            self.rollback()
        return False


class FakeSession:
    def __init__(self, driver, database):
        self._driver = driver
        self.database = database
        self.closed = False

    def run(self, query, parameters=None, metadata=None, **kwargs):
        return self._record(query, parameters, metadata, kwargs)

    def begin_transaction(self, metadata=None, timeout=None):
        return FakeTransaction(self, metadata)

    def _record(self, query, parameters, metadata, kwargs):
        params = dict(parameters or {})
        params.update(kwargs)
        call = {
            "query": query,
            "parameters": params,
            "metadata": metadata,
            "database": self.database,
        }
        self._driver.calls.append(call)
        records = self._driver.next_records
        summary = self._driver.next_summary
        self._driver.next_records = []
        self._driver.next_summary = SimpleNamespace(query="ok")
        return FakeResult(records, summary)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeDriver:
    def __init__(self):
        self.calls = []
        self.sessions = []
        self.closed = False
        self.next_records = []
        self.next_summary = SimpleNamespace(query="ok")

    def session(self, database=None, **kwargs):
        session = FakeSession(self, database)
        self.sessions.append(session)
        return session

    def close(self):
        self.closed = True


@pytest.fixture
def fake_bolt():
    return FakeDriver()


@pytest.fixture
def translator():
    ontology = SimpleNamespace(
        mapping=SimpleNamespace(
            extended_schema={
                "protein": {"represented_as": "node"},
                "gene": {"represented_as": "node"},
                "interaction": {"represented_as": "edge"},
            },
        ),
    )
    mock = MagicMock()
    mock.ontology = ontology
    mock.translate_nodes.side_effect = lambda tuples: [
        BioCypherNode(node_id=item[0], node_label=item[1], properties=item[2]) for item in tuples
    ]
    mock.translate_edges.side_effect = lambda tuples: [
        BioCypherEdge(
            relationship_id=item[0],
            source_id=item[1],
            target_id=item[2],
            relationship_label=item[3],
            properties=item[4],
        )
        for item in tuples
    ]
    return mock


@pytest.fixture
def hydradb_driver(fake_bolt, translator):
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    driver = _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        wipe=False,
        batch_size=1000,
        scope=None,
        driver=fake_bolt,
    )
    yield driver
    driver.close()


def _node_queries(fake_bolt):
    return [call for call in fake_bolt.calls if "MERGE (n {id: row.vertex_id})" in call["query"]]


def _edge_queries(fake_bolt):
    return [call for call in fake_bolt.calls if "MERGE (s)-[r:" in call["query"]]


def test_vertex_id_is_deterministic_60_bit_integer():
    from biocypher.output.connect._hydradb_driver import to_vertex_id

    first = to_vertex_id("UniProt:P12345")
    second = to_vertex_id("UniProt:P12345")

    assert first == second
    assert first == _expected_vertex_id("UniProt:P12345")
    assert isinstance(first, int)
    assert 0 <= first < (1 << 60)


def test_get_connector_returns_hydradb_driver_and_reads_config(translator, fake_bolt):
    from biocypher._config import config as bio_config
    from biocypher._config import reset as reset_config
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    bio_config(
        hydradb={
            "database_name": "kg",
            "uri": "bolt://127.0.0.1:7687",
            "user": "neo4j",
            "password": "secret",
            "wipe": False,
            "batch_size": 250,
            "scope": "run-a",
        },
    )

    with patch("neo4j.GraphDatabase.driver", return_value=fake_bolt):
        connector = get_connector("hydradb", translator)

    assert isinstance(connector, _HydraDBDriver)
    assert connector.database_name == "kg"
    assert connector.batch_size == 250
    assert connector.scope == "run-a"
    connector.close()

    with patch("neo4j.GraphDatabase.driver", return_value=fake_bolt):
        mixed = get_connector("HydraDB", translator)
    assert isinstance(mixed, _HydraDBDriver)
    mixed.close()
    reset_config()


def test_add_biocypher_nodes_emits_hydradb_merge_and_preserves_biocypher_id(
    hydradb_driver,
    fake_bolt,
):
    node = BioCypherNode(
        node_id="UniProt:P1",
        node_label="Protein",
        properties={"name": "TP53", "score": 1.5, "active": True, "empty": None},
    )

    hydradb_driver.add_biocypher_nodes(node)

    queries = _node_queries(fake_bolt)
    assert len(queries) == 1
    query = queries[0]["query"]
    assert "UNWIND $rows AS row" in query
    assert "MERGE (n {id: row.vertex_id})" in query
    assert "SET n:`Protein`" in query
    assert "n.biocypher_id = row.biocypher_id" in query
    assert "MERGE (n:" not in query

    row = queries[0]["parameters"]["rows"][0]
    assert row["vertex_id"] == _expected_vertex_id("UniProt:P1")
    assert row["biocypher_id"] == "UniProt:P1"
    assert row["name"] == "TP53"
    assert row["score"] == 1.5
    assert row["active"] is True
    assert "empty" not in row
    assert "id" not in row or row.get("id") != "UniProt:P1"


def test_add_biocypher_nodes_groups_by_label(hydradb_driver, fake_bolt):
    nodes = [
        BioCypherNode("p1", "Protein", properties={"name": "A"}),
        BioCypherNode("g1", "Gene", properties={"symbol": "TP53"}),
        BioCypherNode("p2", "Protein", properties={"name": "B"}),
    ]

    hydradb_driver.add_biocypher_nodes(nodes)

    queries = _node_queries(fake_bolt)
    labels = []
    for call in queries:
        if "SET n:`Protein`" in call["query"]:
            labels.append("Protein")
            assert all(row["biocypher_id"].startswith("p") for row in call["parameters"]["rows"])
        elif "SET n:`Gene`" in call["query"]:
            labels.append("Gene")
    assert labels == ["Protein", "Gene"] or set(labels) == {"Protein", "Gene"}
    assert len(queries) == 2


def test_add_biocypher_nodes_chunks_at_1000(hydradb_driver, fake_bolt):
    nodes = [BioCypherNode(f"n{i}", "Protein") for i in range(1001)]

    hydradb_driver.add_biocypher_nodes(nodes)

    queries = _node_queries(fake_bolt)
    assert len(queries) == 2
    assert len(queries[0]["parameters"]["rows"]) == 1000
    assert len(queries[1]["parameters"]["rows"]) == 1


def test_add_biocypher_nodes_rejects_invalid_input(hydradb_driver):
    with pytest.raises(ValueError):
        hydradb_driver.add_biocypher_nodes(1)

    with pytest.raises(ValueError):
        hydradb_driver.add_biocypher_nodes("Protein")


def test_add_biocypher_nodes_rejects_explain_and_profile(hydradb_driver):
    node = BioCypherNode("p1", "Protein")

    with pytest.raises(NotImplementedError, match="EXPLAIN"):
        hydradb_driver.add_biocypher_nodes(node, explain=True)

    with pytest.raises(NotImplementedError, match="PROFILE"):
        hydradb_driver.add_biocypher_nodes(node, profile=True)


def test_add_biocypher_edges_upserts_match_merge(hydradb_driver, fake_bolt):
    hydradb_driver.add_biocypher_nodes(
        [BioCypherNode("src", "Protein"), BioCypherNode("tar", "Protein")],
    )
    fake_bolt.calls.clear()

    edge = BioCypherEdge(
        source_id="src",
        target_id="tar",
        relationship_label="INTERACTS_WITH",
        relationship_id="rel-1",
        properties={"score": 0.9},
    )
    hydradb_driver.add_biocypher_edges(edge)

    queries = _edge_queries(fake_bolt)
    assert len(queries) == 1
    query = queries[0]["query"]
    assert "UNWIND $rows AS row" in query
    assert "MATCH (s {id: row.source_vertex}), (d {id: row.destination_vertex})" in query
    assert "MERGE (s)-[r:`INTERACTS_WITH` {id: row.relationship_vertex}]->(d)" in query
    assert "SET " in query
    assert "r.score = row.score" in query

    row = queries[0]["parameters"]["rows"][0]
    assert row["source_vertex"] == _expected_vertex_id("src")
    assert row["destination_vertex"] == _expected_vertex_id("tar")
    assert row["relationship_vertex"] == _expected_vertex_id("rel-1")
    assert row["score"] == 0.9


def test_add_biocypher_edges_without_properties_skips_set(hydradb_driver, fake_bolt):
    edge = BioCypherEdge("src", "tar", "INTERACTS_WITH")
    hydradb_driver.add_biocypher_edges(edge)

    queries = _edge_queries(fake_bolt)
    assert len(queries) == 1
    assert "SET r." not in queries[0]["query"]
    row = queries[0]["parameters"]["rows"][0]
    expected = _expected_vertex_id("src|INTERACTS_WITH|tar")
    assert row["relationship_vertex"] == expected


def test_add_biocypher_edges_handles_rel_as_node(hydradb_driver, fake_bolt):
    interaction = BioCypherNode("int1", "Interaction", properties={"kind": "binding"})
    source_edge = BioCypherEdge("src", "int1", "IS_SOURCE_OF")
    target_edge = BioCypherEdge("tar", "int1", "IS_TARGET_OF")
    rel = BioCypherRelAsNode(interaction, source_edge, target_edge)

    hydradb_driver.add_biocypher_edges(rel)

    node_queries = _node_queries(fake_bolt)
    assert any("SET n:`Interaction`" in call["query"] for call in node_queries)
    edge_queries = _edge_queries(fake_bolt)
    labels = " ".join(call["query"] for call in edge_queries)
    assert "IS_SOURCE_OF" in labels
    assert "IS_TARGET_OF" in labels


def test_add_biocypher_edges_chunks_at_1000(hydradb_driver, fake_bolt):
    edges = [BioCypherEdge(f"s{i}", f"t{i}", "INTERACTS_WITH") for i in range(1001)]

    hydradb_driver.add_biocypher_edges(edges)

    queries = _edge_queries(fake_bolt)
    assert len(queries) == 2
    assert len(queries[0]["parameters"]["rows"]) == 1000
    assert len(queries[1]["parameters"]["rows"]) == 1


def test_add_biocypher_edges_rejects_explain_and_profile(hydradb_driver):
    edge = BioCypherEdge("src", "tar", "INTERACTS_WITH")

    with pytest.raises(NotImplementedError, match="EXPLAIN"):
        hydradb_driver.add_biocypher_edges(edge, explain=True)

    with pytest.raises(NotImplementedError, match="PROFILE"):
        hydradb_driver.add_biocypher_edges(edge, profile=True)


def test_scope_metadata_is_forwarded(fake_bolt, translator):
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    driver = _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        driver=fake_bolt,
        scope="kg-run-7",
    )
    driver.add_biocypher_nodes(BioCypherNode("p1", "Protein"))
    driver.add_biocypher_edges(BioCypherEdge("p1", "p2", "INTERACTS_WITH"))
    driver.close()

    assert fake_bolt.calls
    for call in fake_bolt.calls:
        assert call["metadata"] == {"hydradb.scope": "kg-run-7"}
        assert call["database"] == "default"


def test_add_nodes_and_edges_delegate_through_translator(hydradb_driver, translator):
    hydradb_driver.add_nodes([("p1", "protein", {"name": "TP53"})])
    translator.translate_nodes.assert_called_once()

    hydradb_driver.add_edges([("e1", "p1", "p2", "INTERACTS_WITH", {"score": 1})])
    translator.translate_edges.assert_called_once()


def test_query_returns_records_and_summary(hydradb_driver, fake_bolt):
    fake_bolt.next_records = [{"n": 1}]
    fake_bolt.next_summary = SimpleNamespace(query="RETURN 1")

    records, summary = hydradb_driver.query("RETURN $value AS n", parameters={"value": 1})

    assert records == [{"n": 1}]
    assert summary.query == "RETURN 1"
    assert fake_bolt.calls[-1]["query"] == "RETURN $value AS n"
    assert fake_bolt.calls[-1]["parameters"]["value"] == 1


def test_context_manager_closes_driver(fake_bolt, translator):
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    with _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        driver=fake_bolt,
    ) as driver:
        assert driver is not None

    assert fake_bolt.closed is True


def test_batch_size_is_clamped(fake_bolt, translator):
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    too_big = _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        driver=fake_bolt,
        batch_size=5000,
    )
    too_small = _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        driver=fake_bolt,
        batch_size=0,
    )

    assert too_big.batch_size == 1000
    assert too_small.batch_size == 1
    too_big.close()
    too_small.close()


def test_wipe_deletes_schema_labels(fake_bolt, translator):
    from biocypher.output.connect._hydradb_driver import _HydraDBDriver

    driver = _HydraDBDriver(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        password="token",
        database_name="default",
        translator=translator,
        driver=fake_bolt,
        wipe=True,
    )
    driver.close()

    wipe_queries = [call["query"] for call in fake_bolt.calls]
    joined = "\n".join(wipe_queries)
    assert "DETACH DELETE" in joined
    assert "MATCH (a) RETURN a" not in joined
    assert "apoc." not in joined
    assert "CREATE CONSTRAINT" not in joined
    assert "CALL dbms.components()" not in joined
    assert any("Protein" in query or "protein" in query or "`Protein`" in query for query in wipe_queries) or any(
        "MATCH (n:`" in query for query in wipe_queries
    )
