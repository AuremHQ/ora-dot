"""C5 probe: deliberately failing test to prove CI runs tests. DO NOT MERGE."""


def test_c5_probe_deliberate_failure():
    """Deliberately fails. CI must report this test as FAILED."""
    assert False, "C5 probe failure — CI must report this as RED"
