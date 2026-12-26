"""Serialize RDF graphs against a base IRI without changing any IRI.

RDFLib shortens an IRI by cutting the base off its front. It never checks that the
remainder resolves back: against ``http://example.org/onto#``, ``…/onto#Unit`` becomes
``<Unit>``, which a reader resolves to ``http://example.org/Unit``.
"""

import re
from io import BytesIO
from typing import Any
from urllib.parse import urljoin

from rdflib import Graph, URIRef, plugin
from rdflib.plugins.parsers.notation3 import join
from rdflib.plugins.serializers.turtle import TurtleSerializer
from rdflib.serializer import Serializer

_NAME = re.compile(r"[\w-]+")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def _resolves_back(base: str, short: str, iri: str) -> bool:
    """Tell whether a reader turns ``short`` back into ``iri`` (RFC 3986)."""
    if "#" in base:
        return False  # A reader drops the base's fragment before it resolves.
    if "://" in base and (
        short == ""
        or short.startswith("#")
        or (base.endswith("/") and "?" not in base and _NAME.fullmatch(short))
    ):
        return True  # The usual forms, answered without parsing, for large ontologies.
    try:
        # RDFLib's own reader differs from the standard, for example on "?v=1".
        return urljoin(base, short) == iri == join(base, short)
    except ValueError:
        return False


def serialize_graph(graph: Graph, format: str = "turtle", base: str | None = None) -> str:
    """Serialize ``graph`` as text, shortening only the IRIs that ``base`` can restore."""
    if format == "json-ld":
        base = None  # RDFLib shortens against the base here, but never writes it down.
    serializer: Any = plugin.get(format, Serializer)(graph)
    if base is not None:
        _check_short_iris(serializer, base)
    stream = BytesIO()
    serializer.serialize(stream, base=base, encoding="utf-8")
    return stream.getvalue().decode("utf-8")


def _check_short_iris(serializer: Any, base: str) -> None:
    """Make ``serializer`` keep every IRI whole that its short form would change."""
    shorten = serializer.relativize

    def relativize(iri: Any) -> Any:
        short = shorten(iri)
        return short if short == iri or _resolves_back(base, str(short), str(iri)) else iri

    serializer.relativize = relativize
    if isinstance(serializer, TurtleSerializer):
        preprocess = serializer.preprocessTriple

        def preprocess_triple(triple: Any) -> None:
            preprocess(triple)
            # RDFLib expects to shorten such a predicate, so it declares no prefix for it.
            predicate = triple[1]
            if predicate.startswith(base) and relativize(predicate) == predicate:
                serializer.get_pname(predicate, gen_prefix=True)

        serializer.preprocessTriple = preprocess_triple  # type: ignore[method-assign]
        get_pname = serializer.get_pname

        def get_pname_of_whole_iri(uri: Any, gen_prefix: bool = True) -> str | None:
            # RDFLib would cut a shortened predicate such as <author's> once more, and
            # invent a prefix for it after it has written the file's prefixes.
            if isinstance(uri, URIRef) and not _SCHEME.match(uri):
                return None
            return get_pname(uri, gen_prefix)

        serializer.get_pname = get_pname_of_whole_iri  # type: ignore[method-assign]
