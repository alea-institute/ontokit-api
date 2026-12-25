"""The reset script deletes this checkout's Docker volumes and no others."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reset-dev-environment.sh"
VOLUME = "ontokit-api_postgres_data"


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


class Checkout:
    """A clone in a folder named ontokit-api, with a docker command that records its calls."""

    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "second" / "ontokit-api"
        (self.path / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.path / "scripts")
        self._calls = tmp_path / "calls"
        self._shims = tmp_path / "bin"
        self._shims.mkdir()
        _executable(
            self.path / "scripts" / "setup-zitadel.sh",
            f'echo "setup $ZITADEL_DATA_VOLUME" >> "{self._calls}"',
        )
        _executable(self._shims / "curl", "exit 0")

    def reset(
        self, *args: str, owners: list[Path], volumes: list[str], answer: str = ""
    ) -> tuple[int, str, list[str]]:
        """Run the script; return its exit code, its output, and the recorded calls."""
        _executable(
            self._shims / "docker",
            f'''echo "$@" >> "{self._calls}"
case "$1 $2" in
    "compose config") echo "name: ontokit-api" ;;
    "ps --all") printf "%s\\n" {" ".join(f"'{owner}'" for owner in owners)} ;;
    "volume ls") printf "%s\\n" {" ".join(volumes)} ;;
esac''',
        )
        env = {**os.environ, "PATH": f"{self._shims}{os.pathsep}{os.environ['PATH']}"}
        env.pop("ZITADEL_DATA_VOLUME", None)
        done = subprocess.run(
            ["bash", str(self.path / "scripts" / SCRIPT.name), *args],
            capture_output=True,
            text=True,
            input=answer,
            env=env,
            timeout=30,
        )
        return done.returncode, done.stdout, self._calls.read_text().splitlines()


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def _deletes(calls: list[str]) -> list[str]:
    return [call for call in calls if " down" in call or " rm" in call]


def test_reset_deletes_only_through_compose(checkout: Checkout) -> None:
    code, _, calls = checkout.reset("--yes", owners=[checkout.path], volumes=[VOLUME])

    assert code == 0
    assert _deletes(calls) == ["compose down --volumes"]
    assert "setup ontokit-api_zitadel_data" in calls


def test_reset_stops_when_a_clone_of_the_same_name_owns_the_volumes(
    checkout: Checkout, tmp_path: Path
) -> None:
    first = tmp_path / "first" / "ontokit-api"
    first.mkdir(parents=True)

    code, output, calls = checkout.reset("--yes", owners=[checkout.path, first], volumes=[VOLUME])

    assert code == 1
    assert str(first) in output
    assert _deletes(calls) == []


def test_reset_without_a_question_stops_when_the_owner_is_unknown(checkout: Checkout) -> None:
    code, _, calls = checkout.reset("--yes", owners=[], volumes=[VOLUME])

    assert code == 1
    assert _deletes(calls) == []


@pytest.mark.parametrize(("answer", "deletes"), [("y", ["compose down --volumes"]), ("n", [])])
def test_reset_names_the_volumes_before_it_asks(
    checkout: Checkout, answer: str, deletes: list[str]
) -> None:
    code, output, calls = checkout.reset(owners=[], volumes=[VOLUME], answer=answer)

    assert code == 0
    assert VOLUME in output
    assert _deletes(calls) == deletes


def test_first_reset_needs_no_volumes(checkout: Checkout) -> None:
    code, _, calls = checkout.reset("--yes", owners=[], volumes=[])

    assert code == 0
    assert _deletes(calls) == ["compose down --volumes"]
