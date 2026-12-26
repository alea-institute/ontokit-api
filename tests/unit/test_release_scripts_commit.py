"""The release scripts commit the version file and nothing else."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.parametrize(
    ("script", "args", "before", "after"),
    [
        ("prepare-release.py", [], "0.2.0-dev", "0.2.0"),
        ("set-version.py", ["0.3.0"], "0.2.0", "0.3.0-dev"),
    ],
)
def test_staged_work_stays_out_of_the_version_commit(
    tmp_path: Path, script: str, args: list[str], before: str, after: str
) -> None:
    (tmp_path / "ontokit").mkdir()
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPTS / script, tmp_path / "scripts")
    version_file = tmp_path / "ontokit" / "version.py"
    version_file.write_text(f'VERSION = "{before}"\n')
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_text("released\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Release")
    _git(tmp_path, "config", "user.email", "release@example.org")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "start")
    unrelated.write_text("half done\n")
    _git(tmp_path, "add", "unrelated.txt")

    subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / script), *args],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    assert version_file.read_text() == f'VERSION = "{after}"\n'
    assert _git(tmp_path, "show", "--name-only", "--format=", "HEAD") == "ontokit/version.py"
    assert _git(tmp_path, "diff", "--cached", "--name-only") == "unrelated.txt"
