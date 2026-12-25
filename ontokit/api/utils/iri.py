"""Read entity IRIs from URL paths."""

from urllib.parse import unquote


def iri_from_path(value: str) -> str:
    """Return the IRI a path parameter names.

    The framework has already decoded the path once. Decoding again would change an IRI
    that itself holds an escape, such as ``.../caf%C3%A9``. Only a caller that encoded
    twice leaves the scheme's colon escaped, so only that value is decoded again.
    """
    return value if ":" in value else unquote(value)
