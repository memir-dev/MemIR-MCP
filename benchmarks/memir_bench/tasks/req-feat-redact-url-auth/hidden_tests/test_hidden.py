from requests.utils import redact_url_auth


def test_redacts_password():
    assert redact_url_auth("https://bob:s3cret@host.test:8443/p?q=1#f") == "https://bob:***@host.test:8443/p?q=1#f"


def test_no_password_unchanged():
    for u in ["https://host.test/p", "https://bob@host.test/p", "http://host.test:80/"]:
        assert redact_url_auth(u) == u


def test_password_with_special_chars():
    assert redact_url_auth("http://u:p%40ss@h.test/") == "http://u:***@h.test/"
