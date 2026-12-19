from ora_dot.diffs import unified_diff


def test_newline_only_change():
    old = 'a\n'
    new = 'a'
    diff = unified_diff(old, new, 'test.txt')
    assert diff['text'] != ''
    assert diff['added'] == 0
    assert diff['removed'] == 0
    old = 'a'
    new = 'a\n'
    diff = unified_diff(old, new, 'test.txt')
    assert diff['text'] != ''
    assert diff['added'] == 0
    assert diff['removed'] == 0