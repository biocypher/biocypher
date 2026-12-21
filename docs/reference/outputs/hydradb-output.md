HydraDB is a property-graph database that accepts Bolt connections and an
OpenCypher subset. BioCypher can write translated nodes and edges to a running
HydraDB instance in online mode (`offline: false`) without Neo4j APOC plugins.

## Install the Bolt driver

HydraDB uses the Neo4j Python driver. Install it as an optional extra:

=== "pip"
    ```bash
    pip install biocypher[hydradb]
    ```

=== "uv"
    ```bash
    uv add "biocypher[hydradb]"
    ```

The extra installs `neo4j>=5.0`. If the driver is missing, BioCypher raises an
`ImportError` with the same install commands.

## HydraDB settings

Add a `hydradb` section to `biocypher_config.yaml` and set `dbms: hydradb`
with `offline: false`:

```yaml title="biocypher_config.yaml"
biocypher:
  dbms: hydradb
  offline: false

hydradb:
  database_name: default
  uri: bolt://127.0.0.1:7687
  user: neo4j
  password: ""
  wipe: false
  batch_size: 1000
  scope: null
```

HydraDB reads the bearer token from the Bolt password field. Any username is
accepted; `neo4j` is the usual value. The default local URI is
`bolt://127.0.0.1:7687`.

`batch_size` is clamped to `1..1000` because HydraDB rejects `UNWIND` batches
larger than 1024 rows.

If `scope` is a non-empty string, BioCypher sends
`{"hydradb.scope": "<scope>"}` as Bolt transaction metadata. That keeps
separate biomedical graphs or build runs isolated on one cluster.

## Node identity

HydraDB vertex `id` values are non-negative integers, not arbitrary strings.
BioCypher maps each `node_id` to a deterministic 60-bit integer with BLAKE2b
and stores the original identifier on the node as `biocypher_id`. Queries can
recover the BioCypher ID from that property.

```python
from biocypher import BioCypher

bc = BioCypher(
    dbms="hydradb",
    offline=False,
    schema_config_path="config/schema_config.yaml",
)
bc.write_nodes([("UniProt:P04637", "protein", {"name": "TP53"})])
bc.write_edges([])
```

Look up a node by the original BioCypher ID:

```cypher
MATCH (n:Protein {biocypher_id: "UniProt:P04637"})
RETURN n
```

## Online writes

Online HydraDB writes use native Cypher batches:

- Nodes: `UNWIND $rows AS row MERGE (n {id: row.vertex_id}) SET n:\`Label\`, ...`
- Edges: match both endpoints by integer `id`, then
  `MERGE (s)-[r:\`REL_TYPE\` {id: row.relationship_vertex}]->(d)`

`EXPLAIN` and `PROFILE` are not supported. Calling
`add_biocypher_nodes(..., explain=True)` or `profile=True` raises
`NotImplementedError`.

If `wipe: true`, BioCypher deletes nodes for each node label in the ontology
schema before writing. HydraDB does not accept unanchored full-graph scans or
Neo4j-only commands such as `CREATE CONSTRAINT` and `CALL dbms.components()`.
