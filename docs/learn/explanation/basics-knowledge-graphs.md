# Basics of Knowledge Graphs

A knowledge graph represents entities as **nodes** and connections between
them as **edges**. For example, a graph might connect a publication node to
a dataset node with a `describes` edge. A node or edge can also have
properties, such as a publication's title or a dataset's release date.

Nodes have identifiers so that different sources can refer to the same entity.
Node and edge types describe what the entities and connections mean. For
instance, a graph can distinguish a publication that describes a dataset from
one that cites another publication. Queries can follow those relationships to
find the datasets that a group of publications describes.

In BioCypher, [adapters](adapters.md) turn records from data sources into
nodes and edges. The [schema configuration](schema-config-philosophy.md)
maps them to types defined by [ontologies](ontologies.md), so records from
different sources can use a consistent vocabulary.
