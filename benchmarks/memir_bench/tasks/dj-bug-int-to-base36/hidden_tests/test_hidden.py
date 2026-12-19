from django.utils.http import base36_to_int, int_to_base36


def test_values():
    assert int_to_base36(1000) == "rs"
    assert int_to_base36(35) == "z"


def test_roundtrip():
    for i in list(range(0, 2000, 7)) + [2**40, 2**63 - 1]:
        assert base36_to_int(int_to_base36(i)) == i
