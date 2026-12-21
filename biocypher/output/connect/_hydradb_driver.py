"""BioCypher online connector for HydraDB.

HydraDB speaks Bolt and an OpenCypher subset. This driver uses the Neo4j
Python driver and HydraDB's native ``UNWIND ... MERGE ... SET`` upserts, so
online writes do not need Neo4j APOC plugins.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from biocypher import _misc
from biocypher._create import BioCypherEdge, BioCypherNode
from biocypher._logger import logger
from biocypher._translate import Translator

logger.debug(f"Loading module {__name__}.")

__all__ = ["_HydraDBDriver", "to_vertex_id"]

try:
    import neo4j
except ImportError:  # pragma: no cover - exercised only without the extra
    neo4j = None

_MAX_BATCH_SIZE = 1000
_VERTEX_ID_MASK = (1 << 60) - 1
_IDENTIFIER_RE = re.compile(r"[^0-9A-Za-z_]")
_SCALAR_TYPES = (str, int, float, bool)


def to_vertex_id(value: object) -> int:
    """Map an arbitrary BioCypher identifier to a 60-bit HydraDB vertex id.

    Args:
        value: Original node, edge, or composite identifier.

    Returns:
        Non-negative integer that HydraDB can use as an ``id`` upsert key.
    """
    digest = hashlib.blake2b(str(value).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & _VERTEX_ID_MASK


def _clamp_batch_size(batch_size: int) -> int:
    """Keep UNWIND batches inside HydraDB's admission limit."""
    try:
        size = int(batch_size)
    except (TypeError, ValueError):
        size = _MAX_BATCH_SIZE
    return max(1, min(size, _MAX_BATCH_SIZE))


def _sanitize_identifier(value: str, fallback: str) -> str:
    """Turn a label, type, or property key into a safe Cypher identifier."""
    cleaned = _IDENTIFIER_RE.sub("_", str(value).strip())
    cleaned = cleaned.strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


def _quote_identifier(value: str) -> str:
    """Quote a sanitized identifier for Cypher."""
    return f"`{value}`"


def _convert_property_value(value: Any) -> Any:
    """Convert a BioCypher property into a HydraDB-compatible value.

    ``None`` is returned unchanged so callers can skip the property.
    Nested objects are stored as JSON strings.
    """
    if value is None:
        return None
    if isinstance(value, _SCALAR_TYPES):
        return value
    if isinstance(value, (list, tuple)):
        converted = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, _SCALAR_TYPES):
                converted.append(item)
            else:
                converted.append(json.dumps(item, default=str))
        return converted
    return json.dumps(value, default=str)


def _chunked(rows: list[dict], size: int) -> Iterable[list[dict]]:
    """Yield successive slices of ``rows`` with length at most ``size``."""
    for index in range(0, len(rows), size):
        yield rows[index : index + size]


class _HydraDBDriver:
    """Manage a BioCypher online connection to a HydraDB instance.

    Args:
        uri: Bolt URI of the HydraDB server.
        user: Bolt username. HydraDB accepts any username.
        password: Bolt password. HydraDB reads the bearer token here.
        database_name: HydraDB database name.
        translator: Translator used by ``add_nodes`` and ``add_edges``.
        wipe: If True, delete nodes for schema labels after connecting.
        batch_size: UNWIND batch size, clamped to ``1..1000``.
        scope: Optional HydraDB scope sent as Bolt transaction metadata.
        driver: Optional injected Bolt driver, used by tests.
    """

    def __init__(
        self,
        uri: str,
        user: str,
        password: str,
        database_name: str,
        translator: Translator,
        wipe: bool = False,
        batch_size: int = 1000,
        scope: str | None = None,
        driver: Any | None = None,
        **kwargs,
    ):
        if neo4j is None and driver is None:
            msg = (
                "Neo4j driver is not installed. Install it with: "
                "pip install biocypher[hydradb] or pip install neo4j>=5.0"
            )
            logger.error(msg)
            raise ImportError(msg)

        self.translator = translator
        self.uri = uri
        self.user = user
        self.password = password
        self.database_name = database_name or "default"
        self.wipe = wipe
        self.batch_size = _clamp_batch_size(batch_size)
        self.scope = scope.strip() if isinstance(scope, str) and scope.strip() else None
        self._owns_driver = driver is None

        if driver is not None:
            self._driver = driver
        else:
            self._driver = neo4j.GraphDatabase.driver(uri, auth=(user, password))

        if wipe:
            self._wipe_schema_labels()

    def _tx_metadata(self) -> dict[str, str] | None:
        """Return Bolt transaction metadata for the configured scope."""
        if not self.scope:
            return None
        return {"hydradb.scope": self.scope}

    def _run(self, query: str, parameters: dict | None = None) -> tuple[list, Any]:
        """Run a Cypher query and return ``(records, summary)``."""
        metadata = self._tx_metadata()
        params = parameters or {}

        with self._driver.session(database=self.database_name) as session:
            if metadata:
                tx = session.begin_transaction(metadata=metadata)
                try:
                    result = tx.run(query, params)
                    records = result.data()
                    summary = result.consume()
                    tx.commit()
                except Exception:
                    tx.rollback()
                    raise
                finally:
                    tx.close()
                return records, summary

            result = session.run(query, parameters=params)
            return result.data(), result.consume()

    def _schema_node_labels(self) -> list[str]:
        """Collect PascalCase node labels from the ontology schema."""
        labels: list[str] = []
        ontology = getattr(self.translator, "ontology", None)
        mapping = getattr(ontology, "mapping", None)
        schema = getattr(mapping, "extended_schema", None) or {}

        for name, entry in schema.items():
            if not isinstance(entry, dict):
                continue
            if entry.get("represented_as") != "node":
                continue
            pascal = _misc.sentencecase_to_pascalcase(str(name), sep=r"\s\.")
            labels.append(_sanitize_identifier(pascal, "Node"))

        return labels

    def _wipe_schema_labels(self) -> None:
        """Delete nodes for each schema label.

        HydraDB rejects unanchored ``MATCH (n)`` scans, so wipe walks the
        ontology labels instead of issuing a full-graph match.
        """
        logger.info("Wiping HydraDB nodes for schema labels.")
        for label in self._schema_node_labels():
            query = f"MATCH (n:{_quote_identifier(label)}) DETACH DELETE n"
            self._run(query)

    def add_nodes(self, id_type_tuples: Iterable[tuple]) -> bool:
        """Translate input tuples and upsert the resulting BioCypher nodes.

        Args:
            id_type_tuples: Iterable of ``(id, type, properties)`` tuples.

        Returns:
            True when the upsert finishes.
        """
        nodes = self.translator.translate_nodes(id_type_tuples)
        return self.add_biocypher_nodes(nodes)

    def add_edges(self, id_src_tar_type_tuples: Iterable[tuple]) -> bool:
        """Translate input tuples and upsert the resulting BioCypher edges.

        Args:
            id_src_tar_type_tuples: Iterable of
                ``(id, source, target, type, properties)`` tuples.

        Returns:
            True when the upsert finishes.
        """
        edges = self.translator.translate_edges(id_src_tar_type_tuples)
        return self.add_biocypher_edges(edges)

    def add_biocypher_nodes(
        self,
        nodes: Iterable[BioCypherNode],
        explain: bool = False,
        profile: bool = False,
    ) -> bool:
        """Upsert BioCypher nodes with HydraDB ``UNWIND`` / ``MERGE`` batches.

        Args:
            nodes: BioCypher nodes, or a single node.
            explain: Unsupported on HydraDB.
            profile: Unsupported on HydraDB.

        Returns:
            True when the upsert finishes.

        Raises:
            NotImplementedError: If ``explain`` or ``profile`` is requested.
            ValueError: If the input is not a BioCypher node iterable.
        """
        self._reject_explain_profile(explain, profile)

        try:
            node_list = _misc.to_list(nodes)
            entities = [node.get_dict() for node in node_list]
        except AttributeError as exc:
            msg = "Nodes must have a `get_dict` method."
            logger.error(msg)
            raise ValueError(msg) from exc

        if not entities:
            return True

        logger.info(f"Merging {len(entities)} HydraDB nodes.")
        grouped: dict[tuple[str, tuple[str, ...]], list[dict]] = defaultdict(list)

        for entity in entities:
            row, label, prop_keys = self._node_row(entity)
            grouped[(label, prop_keys)].append(row)

        for (label, prop_keys), rows in grouped.items():
            query = self._node_query(label, prop_keys)
            for chunk in _chunked(rows, self.batch_size):
                self._run(query, {"rows": chunk})

        logger.info("Finished merging HydraDB nodes.")
        return True

    def add_biocypher_edges(
        self,
        edges: Iterable[BioCypherEdge],
        explain: bool = False,
        profile: bool = False,
    ) -> bool:
        """Upsert BioCypher edges, including relationships represented as nodes.

        Args:
            edges: BioCypher edges or ``BioCypherRelAsNode`` objects.
            explain: Unsupported on HydraDB.
            profile: Unsupported on HydraDB.

        Returns:
            True when the upsert finishes.

        Raises:
            NotImplementedError: If ``explain`` or ``profile`` is requested.
            ValueError: If the input is not a BioCypher edge iterable.
        """
        self._reject_explain_profile(explain, profile)

        edges = _misc.ensure_iterable(edges)
        edges = itertools.chain(*(_misc.ensure_iterable(item) for item in edges))

        nodes: list[BioCypherNode] = []
        rels: list[dict] = []

        try:
            for edge in edges:
                if hasattr(edge, "get_node"):
                    nodes.append(edge.get_node())
                    rels.append(edge.get_source_edge().get_dict())
                    rels.append(edge.get_target_edge().get_dict())
                else:
                    rels.append(edge.get_dict())
        except AttributeError as exc:
            msg = "Edges and nodes must have a `get_dict` method."
            logger.error(msg)
            raise ValueError(msg) from exc

        if nodes:
            self.add_biocypher_nodes(nodes)

        if not rels:
            return True

        logger.info(f"Merging {len(rels)} HydraDB edges.")
        grouped: dict[tuple[str, tuple[str, ...]], list[dict]] = defaultdict(list)

        for rel in rels:
            row, rel_type, prop_keys = self._edge_row(rel)
            grouped[(rel_type, prop_keys)].append(row)

        for (rel_type, prop_keys), rows in grouped.items():
            stub_query = "UNWIND $rows AS row MERGE (s {id: row.source_vertex}) MERGE (d {id: row.destination_vertex})"
            edge_query = self._edge_query(rel_type, prop_keys)
            for chunk in _chunked(rows, self.batch_size):
                self._run(stub_query, {"rows": chunk})
                self._run(edge_query, {"rows": chunk})

        logger.info("Finished merging HydraDB edges.")
        return True

    def query(self, query: str, parameters: dict | None = None, **kwargs) -> tuple[list, Any]:
        """Run a parameterized Cypher query.

        Args:
            query: Cypher statement.
            parameters: Query parameters.
            kwargs: Extra parameters merged into ``parameters``.

        Returns:
            Tuple of result records and the Bolt summary.
        """
        params = dict(parameters or {})
        params.update(kwargs)
        return self._run(query, params)

    def close(self) -> None:
        """Close the underlying Bolt driver."""
        if getattr(self, "_driver", None) is not None and hasattr(self._driver, "close"):
            self._driver.close()

    def __enter__(self) -> _HydraDBDriver:
        """Enter a context manager that closes the driver on exit."""
        return self

    def __exit__(self, *exc) -> None:
        """Close the driver when leaving the context manager."""
        self.close()

    def _reject_explain_profile(self, explain: bool, profile: bool) -> None:
        """HydraDB does not support EXPLAIN or PROFILE over Cypher."""
        if explain:
            msg = "HydraDB does not support EXPLAIN over Cypher."
            raise NotImplementedError(msg)
        if profile:
            msg = "HydraDB does not support PROFILE over Cypher."
            raise NotImplementedError(msg)

    def _node_row(self, entity: dict) -> tuple[dict, str, tuple[str, ...]]:
        """Build one UNWIND row for a node upsert."""
        node_id = entity["node_id"]
        label = _sanitize_identifier(entity["node_label"], "Node")
        row: dict[str, Any] = {
            "vertex_id": to_vertex_id(node_id),
            "biocypher_id": str(node_id),
        }

        properties = entity.get("properties") or {}
        for key, value in properties.items():
            if key in {"id", "biocypher_id"}:
                continue
            converted = _convert_property_value(value)
            if converted is None:
                continue
            safe_key = _sanitize_identifier(str(key), "property")
            row[safe_key] = converted

        prop_keys = tuple(sorted(key for key in row if key not in {"vertex_id", "biocypher_id"}))
        return row, label, prop_keys

    def _edge_row(self, rel: dict) -> tuple[dict, str, tuple[str, ...]]:
        """Build one UNWIND row for an edge upsert."""
        source_id = rel["source_id"]
        target_id = rel["target_id"]
        rel_type = _sanitize_identifier(rel["relationship_label"], "RELATED_TO")
        relationship_id = rel.get("relationship_id")

        if relationship_id:
            relationship_vertex = to_vertex_id(relationship_id)
        else:
            relationship_vertex = to_vertex_id(f"{source_id}|{rel['relationship_label']}|{target_id}")

        row: dict[str, Any] = {
            "source_vertex": to_vertex_id(source_id),
            "destination_vertex": to_vertex_id(target_id),
            "relationship_vertex": relationship_vertex,
        }

        if relationship_id:
            row["biocypher_id"] = str(relationship_id)

        properties = rel.get("properties") or {}
        for key, value in properties.items():
            if key in {"id", "biocypher_id"}:
                continue
            converted = _convert_property_value(value)
            if converted is None:
                continue
            safe_key = _sanitize_identifier(str(key), "property")
            row[safe_key] = converted

        reserved = {
            "source_vertex",
            "destination_vertex",
            "relationship_vertex",
        }
        prop_keys = tuple(sorted(key for key in row if key not in reserved))
        return row, rel_type, prop_keys

    def _node_query(self, label: str, prop_keys: tuple[str, ...]) -> str:
        """Return the HydraDB vertex upsert statement for one label."""
        assignments = ["n.biocypher_id = row.biocypher_id"]
        assignments.extend(f"n.{key} = row.{key}" for key in prop_keys)
        set_clause = ", ".join([f"n:{_quote_identifier(label)}", *assignments])
        return f"UNWIND $rows AS row MERGE (n {{id: row.vertex_id}}) SET {set_clause}"

    def _edge_query(self, rel_type: str, prop_keys: tuple[str, ...]) -> str:
        """Return the HydraDB matched-endpoint relationship upsert."""
        query = (
            "UNWIND $rows AS row "
            "MATCH (s {id: row.source_vertex}), (d {id: row.destination_vertex}) "
            f"MERGE (s)-[r:{_quote_identifier(rel_type)} {{id: row.relationship_vertex}}]->(d)"
        )
        if prop_keys:
            assignments = ", ".join(f"r.{key} = row.{key}" for key in prop_keys)
            query = f"{query} SET {assignments}"
        return query
