import pickle

import requests
from requests.adapters import BaseAdapter
from requests.models import Response


class Capture(BaseAdapter):
    def __init__(self):
        super().__init__()
        self.seen = []

    def send(self, request, **kwargs):
        self.seen.append(kwargs.get("timeout"))
        r = Response()
        r.status_code = 200
        r.request = request
        r.url = request.url
        r._content = b""
        return r

    def close(self):
        pass


def _session():
    s = requests.Session()
    cap = Capture()
    s.mount("http://", cap)
    return s, cap


def test_default_is_none():
    s, cap = _session()
    assert s.timeout is None
    s.get("http://example.test/")
    assert cap.seen == [None]


def test_session_timeout_used():
    s, cap = _session()
    s.timeout = 7
    s.get("http://example.test/")
    s.get("http://example.test/", timeout=None)
    assert cap.seen == [7, 7]


def test_explicit_timeout_wins():
    s, cap = _session()
    s.timeout = 7
    s.get("http://example.test/", timeout=2)
    assert cap.seen == [2]


def test_pickle_keeps_timeout():
    s = requests.Session()
    s.timeout = (3, 9)
    assert pickle.loads(pickle.dumps(s)).timeout == (3, 9)
