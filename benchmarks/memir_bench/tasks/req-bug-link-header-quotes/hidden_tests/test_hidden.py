from requests.utils import parse_header_links
from requests.models import Response


def test_parse_quoted_rel():
    v = '<https://api.test/items?page=2>; rel="next", <https://api.test/items?page=9>; rel="last"'
    assert parse_header_links(v) == [
        {"url": "https://api.test/items?page=2", "rel": "next"},
        {"url": "https://api.test/items?page=9", "rel": "last"},
    ]


def test_response_links():
    r = Response()
    r.headers["link"] = '<https://api.test/items?page=2>; rel="next"'
    assert r.links["next"]["url"] == "https://api.test/items?page=2"
