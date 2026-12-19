import base64

import requests
from requests.adapters import HTTPAdapter
from requests.auth import basic_auth_header


def test_new_name():
    assert basic_auth_header("a", "b") == "Basic " + base64.b64encode(b"a:b").decode()


def test_basic_auth_still_works():
    p = requests.Request("GET", "http://x.test/", auth=("a", "b")).prepare()
    assert p.headers["Authorization"] == basic_auth_header("a", "b")


def test_proxy_headers_still_work():
    assert HTTPAdapter().proxy_headers("http://u:p@proxy.test")["Proxy-Authorization"] == basic_auth_header("u", "p")
