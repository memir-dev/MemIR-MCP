import io

import requests
from requests.utils import body_length


def test_body_length():
    assert body_length("Test") == 4
    assert body_length(io.BytesIO(b"abcde")) == 5


def test_content_length_header():
    p = requests.Request("POST", "http://x.test/", data=io.BytesIO(b"abc")).prepare()
    assert p.headers["Content-Length"] == "3"
