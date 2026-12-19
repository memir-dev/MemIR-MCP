from requests.utils import requote_uri, unquote_unreserved


def test_requote_keeps_reserved_and_decodes_unreserved():
    assert requote_uri("http://x.test/a%2Fb%7Ec") == "http://x.test/a%2Fb~c"


def test_unquote_unreserved():
    assert unquote_unreserved("%41%2f%2D") == "A%2f-"
