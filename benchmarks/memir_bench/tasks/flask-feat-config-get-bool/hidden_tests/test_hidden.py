import pytest
from flask import Config


def test_get_bool():
    c = Config(".")
    c.update(A=True, B=" Yes ", C="off", D=1, E=0, F="", G="maybe", H=2)
    assert c.get_bool("A") is True and c.get_bool("B") is True
    assert c.get_bool("C") is False and c.get_bool("D") is True and c.get_bool("E") is False
    assert c.get_bool("F") is False
    assert c.get_bool("MISSING") is False and c.get_bool("MISSING", default=True) is True
    for k in ("G", "H"):
        with pytest.raises(ValueError):
            c.get_bool(k)
