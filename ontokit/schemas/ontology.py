"""Ontology schemas."""

from pydantic import BaseModel


class LocalizedString(BaseModel):
    """A string with language tag, as read from the ontology.

    Unbounded: a limit here would fail the whole class over one long literal.
    """

    value: str
    lang: str = "en"
