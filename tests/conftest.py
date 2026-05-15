"""Pytest configuration for the tests/ tree."""

# test_e2e.py is a top-level script (does its work at import time, then sys.exits).
# It is run directly: `python tests/test_e2e.py`. Pytest cannot collect it as-is.
collect_ignore = ["test_e2e.py"]
