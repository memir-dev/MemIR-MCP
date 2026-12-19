from requests.utils import get_auth_from_url
from requests.adapters import HTTPAdapter


def test_unquotes_credentials():
    assert get_auth_from_url("http://user%40corp:p%23ss@proxy.local:3128") == ("user@corp", "p#ss")


def test_no_credentials_are_empty_strings():
    assert get_auth_from_url("http://proxy.local:3128") == ("", "")


def test_proxy_header_uses_decoded_credentials():
    h = HTTPAdapter().proxy_headers("http://user%40corp:p%23ss@proxy.local:3128")
    import base64
    assert base64.b64decode(h["Proxy-Authorization"].split()[1]) == b"user@corp:p#ss"
