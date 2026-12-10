"""Build embeddable text from entity RDF triples."""

from collections.abc import Iterator

from rdflib import Graph, URIRef
from rdflib import Literal as RDFLiteral
from rdflib.namespace import OWL, RDFS, SKOS


def build_embedding_text(graph: Graph, entity_uri: URIRef, entity_type: str) -> str:
    """Build a text representation of an entity for embedding.

    Format: "{type}: {label}. {comment}. Parents: {parents}. Also known as: {alt_labels}"
    Compare rendered strings lexically so selection and ordering are independent of graph order.
    """
    parts: list[str] = []

    # Primary label
    labels = sorted(_literal_texts(graph, entity_uri, RDFS.label))
    primary_label = labels[0] if labels else _local_name(str(entity_uri))
    parts.append(f"{entity_type}: {primary_label}")

    # Comments/definitions
    description = min(_literal_texts(graph, entity_uri, RDFS.comment), default=None)
    if description is None:
        description = min(_literal_texts(graph, entity_uri, SKOS.definition), default=None)
    if description is not None:
        parts.append(description)

    # Parents (use subPropertyOf for properties, subClassOf for classes)
    parent_pred = RDFS.subPropertyOf if entity_type == "property" else RDFS.subClassOf
    parent_labels = []
    for parent in graph.objects(entity_uri, parent_pred):
        if isinstance(parent, URIRef) and parent != OWL.Thing:
            parent_label = min(
                _literal_texts(graph, parent, RDFS.label),
                default=_local_name(str(parent)),
            )
            parent_labels.append(parent_label)
    if parent_labels:
        parts.append(f"Parents: {', '.join(sorted(parent_labels))}")

    # Alternative labels
    alt_labels = list(_literal_texts(graph, entity_uri, SKOS.altLabel))
    alt_labels.extend(label for label in labels[1:] if label != primary_label)
    if alt_labels:
        parts.append(f"Also known as: {', '.join(sorted(alt_labels))}")

    return ". ".join(parts)


def _literal_texts(graph: Graph, subject: URIRef, predicate: URIRef) -> Iterator[str]:
    for value in graph.objects(subject, predicate):
        if isinstance(value, RDFLiteral):
            yield str(value)


def _local_name(iri: str) -> str:
    """Extract local name from IRI."""
    if "#" in iri:
        return iri.split("#")[-1]
    return iri.rsplit("/", 1)[-1]
