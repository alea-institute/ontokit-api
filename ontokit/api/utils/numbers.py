"""Number limits that keep a request inside what PostgreSQL can hold."""

from typing import Annotated

from fastapi import Path

# Pull request numbers are 32-bit columns; OFFSET takes a 64-bit integer.
MAX_INT32 = 2**31 - 1
MAX_INT64 = 2**63 - 1

PullRequestNumber = Annotated[int, Path(le=MAX_INT32)]
