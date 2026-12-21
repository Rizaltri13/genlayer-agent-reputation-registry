"""Unit tests for the pure helpers in agent_reputation_registry.py.

The contract file imports the GenVM `genlayer` module, which only
exists inside validators, so the helpers are extracted with `ast`
and executed in isolation. Run with any Python 3:

    python tests/test_logic.py
"""
import ast
import datetime
import os
import sys

CONTRACT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "agent_reputation_registry.py")


def load_helpers(*names):
    src = open(CONTRACT).read()
    tree = ast.parse(src)
    wanted = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            wanted.append(node)
    assert len(wanted) == len(names), f"helpers not found: {names}"
    module = ast.Module(body=wanted, type_ignores=[])
    namespace = {}
    exec(compile(module, CONTRACT, "exec"), namespace)
    return namespace


def test_epoch_seconds(ns):
    f = ns["_epoch_seconds"]
    assert f("1970-01-01T00:00:00Z") == 0
    assert f("1970-01-02T00:00:00Z") == 86400
    assert f("1970-01-01T01:02:03Z") == 3723
    # Fractional seconds are ignored (only whole seconds are parsed).
    assert f("1970-01-01T00:00:00.999Z") == 0
    # Cross-check a spread of dates against the stdlib, including
    # leap days and year boundaries.
    cases = [
        "2000-02-29T12:00:00Z",
        "2024-02-29T23:59:59Z",
        "2026-12-21T03:58:52Z",
        "2027-01-01T00:00:00Z",
        "2100-03-01T00:00:00Z",
    ]
    for iso in cases:
        expected = int(datetime.datetime.strptime(
            iso, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc).timestamp())
        assert f(iso) == expected, (iso, f(iso), expected)


def test_score_band(ns):
    f = ns["_score_band"]
    assert [f(s) for s in (0, 1, 2, 3)] == [0, 0, 0, 0]
    assert [f(s) for s in (4, 5, 6)] == [1, 1, 1]
    assert [f(s) for s in (7, 8)] == [2, 2]
    assert [f(s) for s in (9, 10)] == [3, 3]
    # Bands are monotone across the full 0-10 range.
    bands = [f(s) for s in range(11)]
    assert bands == sorted(bands)


def test_tier(ns):
    f = ns["_tier"]
    assert f(0, 0) == "NEW"
    assert f(1000, 0) == "NEW"          # no evaluations yet
    assert f(800, 3) == "TRUSTED"
    assert f(1000, 5) == "TRUSTED"
    assert f(800, 2) == "ESTABLISHED"   # TRUSTED needs >= 3 evals
    assert f(650, 2) == "ESTABLISHED"
    assert f(649, 4) == "EMERGING"
    assert f(400, 1) == "EMERGING"
    assert f(399, 3) == "LOW"
    assert f(0, 1) == "LOW"


def main():
    ns = load_helpers("_epoch_seconds", "_score_band", "_tier")
    test_epoch_seconds(ns)
    test_score_band(ns)
    test_tier(ns)
    print("test_logic: all tests passed")


if __name__ == "__main__":
    sys.exit(main())
