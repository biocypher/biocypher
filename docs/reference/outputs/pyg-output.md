When setting the `dbms` parameter in the `biocypher_config.yaml` to `pyg`, the
BioCypher Knowledge Graph is transformed into a [PyTorch Geometric
HeteroData](https://pytorch-geometric.readthedocs.io/en/latest/generated/torch_geometric.data.HeteroData.html)
object, ready to be used with graph neural networks.

PyTorch and PyTorch Geometric are optional dependencies. Install them with:

```bash
uv add "biocypher[pyg]"
# or
pip install "biocypher[pyg]"
```

## PyG settings

At the moment, we don't implement any specific configuration options for PyG.
Feel free to reach out and create issues or pull requests if you need specific
configuration options. They would be added to the configuration similarly as for
other outputs:

```yaml title="biocypher_config.yaml"

pyg:
  ### PyTorch Geometric configuration ###
```

## Graph structure

- **Node types** are the node labels BioCypher assigns (the same ones used as
  keys in the `pandas` output), not the `input_label` of your adapter. **Edge
  types** are `(source type, edge label, target type)` triples. An edge label that connects more than one pair of node
  types becomes one edge type per pair.
- Type names are restricted to letters, digits and `_`, because `to_hetero`
  generates code from them: any other run of characters is replaced by a single
  `_`. With an ontology like Biolink, the names may therefore differ from the
  class names in your schema configuration.
- Within each type, nodes are sorted by their BioCypher id. Edges keep the order
  in which they were added.
- Numeric and boolean node properties form the feature matrix `x` of each node
  type, with columns sorted by property name. A node that lacks one of these
  properties gets `NaN` in that column. Node types without numeric or boolean
  properties have no `x`.
- Edges whose source or target node was not added are skipped with a warning.

Everything else is kept in a separate dictionary of mappings, so that tensor
positions can be traced back to BioCypher:

| Key | Content |
|-----|---------|
| `node_index` | For each node type, a dictionary from BioCypher id to row in the tensors |
| `node_features` | For each node type, the property name of each column of `x` |
| `node_properties` | For each node type, the remaining properties of each node, in row order |
| `edge_ids` | For each edge type, the BioCypher id of each edge, in the order of `edge_index` (`<source id>_<target id>` if the edge has no id) |
| `edge_properties` | For each edge type, the properties of each edge, in the order of `edge_index` |

Edge types are keyed as `"<source type>|<edge label>|<target type>"`.

## Offline mode

### Running BioCypher

After running BioCypher with the `offline` parameter set to `true` and the
`dbms` set to `pyg`, the output folder contains:

- `pyg_graph.pt`: The graph, saved with `torch.save` as
  `HeteroData.to_dict()`, so that it can be loaded with
  `torch.load(..., weights_only=True)`.

- `pyg_mappings.json`: The mappings described above. For large graphs this file
  can be much larger than the graph itself, since it holds every id and
  non-numeric property.

- `import_pyg.py`: A Python script to load both files. It uses paths relative to
  the output folder, so run it from there.

!!! note "Note"
    If any of the files is missing make sure to run `bc.write_import_call()`.

To map the output of a model back to BioCypher, use the mappings:

```python
import json

import torch

from torch_geometric.data import HeteroData

data = HeteroData.from_dict(torch.load("pyg_graph.pt", weights_only=True))
with open("pyg_mappings.json", encoding="utf-8") as f:
    mappings = json.load(f)

# BioCypher id of node 0 of type "protein"
ids = {i: node_id for node_id, i in mappings["node_index"]["protein"].items()}
ids[0]

# BioCypher id of edge 0 of a "protein protein interaction" edge type
mappings["edge_ids"]["protein|protein_protein_interaction|protein"][0]
```

## Online mode

After running BioCypher with the `offline` parameter set to `false` and the
`dbms` set to `pyg`, you can get the in-memory `HeteroData` representation of
the Knowledge Graph directly from BioCypher by calling the `get_kg()` function.

```python
# Initialize BioCypher
bc = BioCypher(
    biocypher_config_path="biocypher_config.yaml",
    schema_config_path="schema_config.yaml",
)

# Add nodes and edges
bc.add_nodes(nodes)
bc.add_edges(edges)

# Get the in-memory representation of the Knowledge Graph
data = bc.get_kg()
```

## Using the graph with a model

The graph is exported as it is in BioCypher: edges keep their direction and
nothing is added. Most PyG models need some preparation first:

- **Message passing into every node type.** `to_hetero` needs every node type to
  receive edges. Otherwise the forward pass fails with an error like
  `Cannot generate a graph node 'relu' for type 'gene' since it does not exist`.
  Adding reverse edges with `torch_geometric.transforms.ToUndirected()` is the
  usual fix.
- **Features for every node type.** Give node types without `x` some features,
  for example `torch.ones(num_nodes, 1)` or a learnable embedding, and replace
  missing values in `x` (`torch.nan_to_num`).
- **Edge positions.** For an edge type whose source and target types are the
  same, `ToUndirected` adds the reverse edges to the same `edge_index` and
  reorders it, so its positions no longer match `edge_ids`. Map edges back to
  BioCypher on the exported graph, or add the reverse edge types yourself.
  For edge types between different node types, `ToUndirected` leaves the
  original edges untouched and adds a separate `rev_` edge type.
- **Neighbor sampling.** `NeighborLoader` and `LinkNeighborLoader` need
  [pyg-lib](https://github.com/pyg-team/pyg-lib) or `torch-sparse`, which are
  not installed by the `pyg` extra.

```python
import torch
import torch_geometric.transforms as T

data = T.ToUndirected()(data)
for node_type in data.node_types:
    store = data[node_type]
    if "x" not in store:
        store.x = torch.ones(store.num_nodes, 1)
    store.x = torch.nan_to_num(store.x)
```
