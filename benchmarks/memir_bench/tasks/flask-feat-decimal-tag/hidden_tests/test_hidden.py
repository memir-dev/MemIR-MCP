from decimal import Decimal

from flask.json.tag import TaggedJSONSerializer


def test_decimal_roundtrip():
    s = TaggedJSONSerializer()
    for v in [Decimal("1.10"), Decimal("-0.000"), Decimal("12345678901234567890.123")]:
        out = s.loads(s.dumps(v))
        assert isinstance(out, Decimal) and str(out) == str(v)


def test_nested():
    s = TaggedJSONSerializer()
    v = {"a": [Decimal("2.50"), (Decimal("3"),)], "b": 1}
    assert s.loads(s.dumps(v)) == v
    assert " dec" in s.tags
