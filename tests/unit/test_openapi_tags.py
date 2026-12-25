"""The OpenAPI document must describe exactly the groups of routes that exist."""

from collections.abc import Iterator

from ontokit.main import app

# Mounted only where its reviewers are configured.
CONDITIONAL = {"PR Party"}


def _operation_tags() -> Iterator[tuple[str, list[str]]]:
    for path, methods in app.openapi()["paths"].items():
        for method, operation in methods.items():
            yield f"{method} {path}", operation.get("tags", [])


def test_every_group_is_described_and_real() -> None:
    declared = [tag["name"] for tag in app.openapi()["tags"]]
    used = {tag for _, tags in _operation_tags() for tag in tags}

    assert len(declared) == len(set(declared))
    assert used - set(declared) == set()
    assert set(declared) - used <= CONDITIONAL


def test_no_operation_repeats_a_group() -> None:
    assert [name for name, tags in _operation_tags() if len(tags) != len(set(tags))] == []
