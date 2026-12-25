"""The reset script deletes this checkout's Docker volumes and no others."""

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reset-dev-environment.sh"


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def test_reset_leaves_volumes_of_other_checkouts_alone(tmp_path: Path) -> None:
    checkout = tmp_path / "second-clone"
    (checkout / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, checkout / "scripts")
    _executable(checkout / "scripts" / "setup-zitadel.sh", "exit 0")
    commands = tmp_path / "commands"
    shims = tmp_path / "bin"
    shims.mkdir()
    _executable(shims / "docker", f'echo "$@" >> "{commands}"')
    _executable(shims / "curl", "exit 0")

    subprocess.run(
        ["bash", str(checkout / "scripts" / SCRIPT.name), "--yes"],
        check=True,
        capture_output=True,
        env={**os.environ, "PATH": f"{shims}{os.pathsep}{os.environ['PATH']}"},
        timeout=30,
    )

    calls = commands.read_text().splitlines()
    assert "compose down --volumes" in calls
    assert [call for call in calls if call.startswith("volume")] == []
