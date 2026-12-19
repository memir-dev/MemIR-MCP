"""Tier 2 task suite definition (20 tasks, fixed before any agent run — committed 2026-12-19).

Each task is materialized by `build_tasks.py` into tasks/<id>/ with:
  task.json, prompt.md, setup.patch (pinned repo -> start state), reference.patch (start -> solution),
  hidden_tests/ (copied in only at grading time).
Edit ops: {"file", "old", "new"} exact single replacement, or {"rename", "to", "paths"} whole-word rename.
"""
from __future__ import annotations

DJANGO_CONF = '''import django
from django.conf import settings

if not settings.configured:
    settings.configure(USE_I18N=False, USE_TZ=True, SECRET_KEY="bench")
    django.setup()
'''

TASKS = [
    # ------------------------------------------------------------------ requests: bug fixes
    {
        "id": "req-bug-proxy-auth-unquote", "repo": "requests", "kind": "bugfix", "difficulty": "easy",
        "prompt": "Proxy credentials that contain percent-encoded characters are sent to the proxy still encoded. "
                  "For example with the proxy URL `http://user%40corp:p%23ss@proxy.local:3128` the Proxy-Authorization "
                  "header is built from `user%40corp` / `p%23ss` instead of `user@corp` / `p#ss`. Also, a proxy URL "
                  "with no credentials should yield empty credentials (`('', '')`), not `None`s. Find and fix the bug.",
        "setup": [{"file": "src/requests/utils.py",
                   "old": "        auth = (unquote(parsed.username), unquote(parsed.password))  # type: ignore[arg-type]\n    except (AttributeError, TypeError):",
                   "new": "        auth = (parsed.username, parsed.password)  # type: ignore[assignment]\n    except (AttributeError, TypeError):"}],
        "reference": [{"file": "src/requests/utils.py",
                       "old": "        auth = (parsed.username, parsed.password)  # type: ignore[assignment]\n    except (AttributeError, TypeError):",
                       "new": "        auth = (unquote(parsed.username), unquote(parsed.password))  # type: ignore[arg-type]\n    except (AttributeError, TypeError):"}],
        "hidden_tests": {"test_hidden.py": '''from requests.utils import get_auth_from_url
from requests.adapters import HTTPAdapter


def test_unquotes_credentials():
    assert get_auth_from_url("http://user%40corp:p%23ss@proxy.local:3128") == ("user@corp", "p#ss")


def test_no_credentials_are_empty_strings():
    assert get_auth_from_url("http://proxy.local:3128") == ("", "")


def test_proxy_header_uses_decoded_credentials():
    h = HTTPAdapter().proxy_headers("http://user%40corp:p%23ss@proxy.local:3128")
    import base64
    assert base64.b64decode(h["Proxy-Authorization"].split()[1]) == b"user@corp:p#ss"
'''},
    },
    {
        "id": "req-bug-requote-unreserved", "repo": "requests", "kind": "bugfix", "difficulty": "medium",
        "prompt": "URL re-quoting is broken: `requests.utils.requote_uri('http://x.test/a%2Fb%7Ec')` now returns a URL in "
                  "which the reserved `%2F` has been decoded to `/` while the unreserved `%7E` stays encoded. It must do the "
                  "opposite: un-escape only unreserved characters (letters, digits, `-._~`) and keep reserved ones encoded. "
                  "Find and fix the bug.",
        "setup": [{"file": "src/requests/utils.py", "old": "            if c in UNRESERVED_SET:\n                parts[i] = c + parts[i][2:]",
                   "new": "            if c not in UNRESERVED_SET:\n                parts[i] = c + parts[i][2:]"}],
        "reference": [{"file": "src/requests/utils.py", "old": "            if c not in UNRESERVED_SET:\n                parts[i] = c + parts[i][2:]",
                       "new": "            if c in UNRESERVED_SET:\n                parts[i] = c + parts[i][2:]"}],
        "hidden_tests": {"test_hidden.py": '''from requests.utils import requote_uri, unquote_unreserved


def test_requote_keeps_reserved_and_decodes_unreserved():
    assert requote_uri("http://x.test/a%2Fb%7Ec") == "http://x.test/a%2Fb~c"


def test_unquote_unreserved():
    assert unquote_unreserved("%41%2f%2D") == "A%2f-"
'''},
    },
    {
        "id": "req-bug-link-header-quotes", "repo": "requests", "kind": "bugfix", "difficulty": "medium",
        "prompt": "`Response.links` keeps the double quotes around quoted Link-header parameters. With the header "
                  "`<https://api.test/items?page=2>; rel=\"next\", <https://api.test/items?page=9>; rel=\"last\"` the parsed "
                  "links have `rel` equal to `'\"next\"'` instead of `'next'`, so `response.links['next']` raises KeyError. "
                  "Find and fix the bug.",
        "setup": [{"file": "src/requests/utils.py",
                   "old": "            link[key.strip(replace_chars)] = value.strip(replace_chars)",
                   "new": "            link[key.strip(replace_chars)] = value.strip()"}],
        "reference": [{"file": "src/requests/utils.py",
                       "old": "            link[key.strip(replace_chars)] = value.strip()",
                       "new": "            link[key.strip(replace_chars)] = value.strip(replace_chars)"}],
        "hidden_tests": {"test_hidden.py": '''from requests.utils import parse_header_links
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
'''},
    },
    # ------------------------------------------------------------------ requests: features
    {
        "id": "req-feat-session-timeout", "repo": "requests", "kind": "feature", "difficulty": "medium",
        "prompt": "Add a session-wide default timeout. `requests.Session` gets a new attribute `timeout` (default `None`). "
                  "When a request made through the session does not pass `timeout` (or passes `None`), the session's "
                  "`timeout` must be used; an explicit per-request `timeout` always wins. The attribute must survive "
                  "pickling a Session (like the other session attributes).",
        "setup": [],
        "reference": [
            {"file": "src/requests/sessions.py", "old": "        \"max_redirects\",\n    ]",
             "new": "        \"max_redirects\",\n        \"timeout\",\n    ]"},
            {"file": "src/requests/sessions.py", "old": "        self.max_redirects = DEFAULT_REDIRECT_LIMIT\n",
             "new": "        self.max_redirects = DEFAULT_REDIRECT_LIMIT\n\n        #: Default timeout used when a request does not pass one.\n        self.timeout = None\n"},
            {"file": "src/requests/sessions.py", "old": "        send_kwargs = {\n            \"timeout\": timeout,",
             "new": "        if timeout is None:\n            timeout = self.timeout\n        send_kwargs = {\n            \"timeout\": timeout,"},
        ],
        "hidden_tests": {"test_hidden.py": '''import pickle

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
'''},
    },
    {
        "id": "req-feat-redact-url-auth", "repo": "requests", "kind": "feature", "difficulty": "easy",
        "prompt": "Add a public helper `requests.utils.redact_url_auth(url: str) -> str` for safe logging: if the URL "
                  "contains a password, replace the password with `***` and keep everything else (scheme, username, host, "
                  "port, path, query, fragment) unchanged. URLs without a password are returned unchanged. "
                  "Example: `redact_url_auth('https://bob:s3cret@host.test:8443/p?q=1')` -> `'https://bob:***@host.test:8443/p?q=1'`.",
        "setup": [],
        "reference": [{"file": "src/requests/utils.py",
                       "old": "def urldefragauth(url: str) -> str:",
                       "new": "def redact_url_auth(url: str) -> str:\n    \"\"\"Return ``url`` with any password replaced by ``***`` (for logging).\"\"\"\n    parsed = urlparse(url)\n    if parsed.password is None:\n        return url\n    userinfo, _, hostinfo = parsed.netloc.rpartition(\"@\")\n    user = userinfo.split(\":\", 1)[0]\n    return urlunparse(parsed._replace(netloc=f\"{user}:***@{hostinfo}\"))\n\n\ndef urldefragauth(url: str) -> str:"}],
        "hidden_tests": {"test_hidden.py": '''from requests.utils import redact_url_auth


def test_redacts_password():
    assert redact_url_auth("https://bob:s3cret@host.test:8443/p?q=1#f") == "https://bob:***@host.test:8443/p?q=1#f"


def test_no_password_unchanged():
    for u in ["https://host.test/p", "https://bob@host.test/p", "http://host.test:80/"]:
        assert redact_url_auth(u) == u


def test_password_with_special_chars():
    assert redact_url_auth("http://u:p%40ss@h.test/") == "http://u:***@h.test/"
'''},
    },
    # ------------------------------------------------------------------ requests: refactors
    {
        "id": "req-ref-basic-auth-header", "repo": "requests", "kind": "refactor", "difficulty": "medium",
        "prompt": "Rename the private helper `_basic_auth_str` (defined in `requests.auth`) to the public name "
                  "`basic_auth_header`. Update every definition, import and call site in `src/` and `tests/`. Do not keep "
                  "an alias: after the change the old name must not appear anywhere in `src/` or `tests/`. Behavior must "
                  "not change.",
        "setup": [],
        "reference": [{"rename": "_basic_auth_str", "to": "basic_auth_header", "paths": ["src", "tests"]}],
        "static": [{"absent": r"\b_basic_auth_str\b", "paths": ["src", "tests"]}],
        "hidden_tests": {"test_hidden.py": '''import base64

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
'''},
    },
    {
        "id": "req-ref-body-length", "repo": "requests", "kind": "refactor", "difficulty": "medium",
        "prompt": "Rename `requests.utils.super_len` to `body_length`. Update the definition and every import / call "
                  "site in `src/` and `tests/` (including test names or docstrings that mention it). Do not keep an alias: "
                  "the identifier `super_len` must not appear anywhere in `src/` or `tests/` afterwards. Behavior must not change.",
        "setup": [],
        "reference": [{"rename": "super_len", "to": "body_length", "paths": ["src", "tests"]}],
        "static": [{"absent": r"\bsuper_len\b", "paths": ["src", "tests"]}],
        "hidden_tests": {"test_hidden.py": '''import io

import requests
from requests.utils import body_length


def test_body_length():
    assert body_length("Test") == 4
    assert body_length(io.BytesIO(b"abcde")) == 5


def test_content_length_header():
    p = requests.Request("POST", "http://x.test/", data=io.BytesIO(b"abc")).prepare()
    assert p.headers["Content-Length"] == "3"
'''},
    },
    # ------------------------------------------------------------------ requests: understanding
    {
        "id": "req-q-merge-setting-callers", "repo": "requests", "kind": "question", "difficulty": "easy",
        "prompt": "Code-understanding question (do not modify any source file). List every function or method in "
                  "`src/requests/` that directly calls `merge_setting` (i.e. contains a call expression `merge_setting(...)`).",
        "setup": [], "reference": [],
        "answer": ["src/requests/sessions.py::Session.merge_environment_settings",
                   "src/requests/sessions.py::Session.prepare_request",
                   "src/requests/sessions.py::merge_hooks"],
        "hidden_tests": {},
    },
    # ------------------------------------------------------------------ flask: bug fixes
    {
        "id": "flask-bug-get-namespace", "repo": "flask", "kind": "bugfix", "difficulty": "easy",
        "prompt": "`app.config.get_namespace('IMAGE_STORE_')` returns keys with their first character missing: with "
                  "`IMAGE_STORE_TYPE='fs'` configured it returns `{'ype': 'fs'}` instead of `{'type': 'fs'}`. "
                  "Find and fix the bug.",
        "setup": [{"file": "src/flask/config.py", "old": "                key = k[len(namespace) :]",
                   "new": "                key = k[len(namespace) + 1 :]"}],
        "reference": [{"file": "src/flask/config.py", "old": "                key = k[len(namespace) + 1 :]",
                       "new": "                key = k[len(namespace) :]"}],
        "hidden_tests": {"test_hidden.py": '''from flask import Flask


def test_get_namespace():
    app = Flask("t")
    app.config.update(IMAGE_STORE_TYPE="fs", IMAGE_STORE_PATH="/x", OTHER=1)
    assert app.config.get_namespace("IMAGE_STORE_") == {"type": "fs", "path": "/x"}
    assert app.config.get_namespace("IMAGE_STORE_", lowercase=False) == {"TYPE": "fs", "PATH": "/x"}
    assert app.config.get_namespace("IMAGE_STORE_", trim_namespace=False) == {"image_store_type": "fs", "image_store_path": "/x"}
'''},
    },
    {
        "id": "flask-bug-flash-category-filter", "repo": "flask", "kind": "bugfix", "difficulty": "easy",
        "prompt": "`get_flashed_messages(category_filter=['error'])` returns an empty list even though messages were "
                  "flashed with category `'error'`. Filtering by category must return only messages of the given categories. "
                  "Find and fix the bug.",
        "setup": [{"file": "src/flask/helpers.py", "old": "        flashes = list(filter(lambda f: f[0] in category_filter, flashes))",
                   "new": "        flashes = list(filter(lambda f: f[1] in category_filter, flashes))"}],
        "reference": [{"file": "src/flask/helpers.py", "old": "        flashes = list(filter(lambda f: f[1] in category_filter, flashes))",
                       "new": "        flashes = list(filter(lambda f: f[0] in category_filter, flashes))"}],
        "hidden_tests": {"test_hidden.py": '''from flask import Flask, flash, get_flashed_messages


def test_category_filter():
    app = Flask("t")
    app.secret_key = "k"
    with app.test_request_context():
        flash("boom", "error")
        flash("hi", "info")
        assert get_flashed_messages(category_filter=["error"]) == ["boom"]
    with app.test_request_context():
        flash("boom", "error")
        flash("hi", "info")
        assert get_flashed_messages(with_categories=True, category_filter=["info"]) == [("info", "hi")]
'''},
    },
    {
        "id": "flask-bug-prefixed-env-case", "repo": "flask", "kind": "bugfix", "difficulty": "medium",
        "prompt": "`app.config.from_prefixed_env()` stores keys in lower case: with the environment variable "
                  "`FLASK_SECRET_KEY=abc` set, the value ends up in `app.config['secret_key']` instead of "
                  "`app.config['SECRET_KEY']` (nested keys like `FLASK_DB__HOST` are affected too). Keys must keep the case "
                  "of the environment variable (after removing the prefix). Find and fix the bug.",
        "setup": [{"file": "src/flask/config.py", "old": "            key = key.removeprefix(prefix)\n",
                   "new": "            key = key.removeprefix(prefix).lower()\n"}],
        "reference": [{"file": "src/flask/config.py", "old": "            key = key.removeprefix(prefix).lower()\n",
                       "new": "            key = key.removeprefix(prefix)\n"}],
        "hidden_tests": {"test_hidden.py": '''from flask import Flask


def test_prefixed_env_case(monkeypatch):
    monkeypatch.setenv("FLASK_SECRET_KEY", "abc")
    monkeypatch.setenv("FLASK_DB__HOST", '"db.local"')
    app = Flask("t")
    app.config.from_prefixed_env()
    assert app.config["SECRET_KEY"] == "abc"
    assert app.config["DB"] == {"HOST": "db.local"}
    assert "secret_key" not in app.config
'''},
    },
    # ------------------------------------------------------------------ flask: features
    {
        "id": "flask-feat-decimal-tag", "repo": "flask", "kind": "feature", "difficulty": "medium",
        "prompt": "Flask's session serializer (`flask.json.tag.TaggedJSONSerializer`) cannot round-trip "
                  "`decimal.Decimal` values. Add built-in support: `Decimal` values (also nested inside dicts, lists and "
                  "tuples) must come back from `loads(dumps(value))` as equal `Decimal` instances with the exact same digits "
                  "(e.g. `Decimal('1.10')` stays `Decimal('1.10')`). Register it by default for every serializer and use the "
                  "tag key `\" dec\"`.",
        "setup": [],
        "reference": [
            {"file": "src/flask/json/tag.py", "old": "class TaggedJSONSerializer:",
             "new": "class TagDecimal(JSONTag):\n    __slots__ = ()\n    key = \" dec\"\n\n    def check(self, value: t.Any) -> bool:\n        from decimal import Decimal\n\n        return isinstance(value, Decimal)\n\n    def to_json(self, value: t.Any) -> t.Any:\n        return str(value)\n\n    def to_python(self, value: t.Any) -> t.Any:\n        from decimal import Decimal\n\n        return Decimal(value)\n\n\nclass TaggedJSONSerializer:"},
            {"file": "src/flask/json/tag.py", "old": "        TagDateTime,\n    ]", "new": "        TagDateTime,\n        TagDecimal,\n    ]"},
        ],
        "hidden_tests": {"test_hidden.py": '''from decimal import Decimal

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
'''},
    },
    {
        "id": "flask-feat-config-get-bool", "repo": "flask", "kind": "feature", "difficulty": "easy",
        "prompt": "Add `Config.get_bool(key, default=False)` to `flask.Config`. It returns the config value as a bool: "
                  "real bools are returned as-is; strings are matched case-insensitively and ignoring surrounding whitespace "
                  "(`'1'`, `'true'`, `'yes'`, `'on'` -> True; `'0'`, `'false'`, `'no'`, `'off'`, `''` -> False); "
                  "ints 0/1 map to False/True; a missing key returns `default`; any other value raises `ValueError`.",
        "setup": [],
        "reference": [{"file": "src/flask/config.py", "old": "    def __repr__(self) -> str:",
                       "new": "    def get_bool(self, key: str, default: bool = False) -> bool:\n        \"\"\"Return a config value interpreted as a boolean.\"\"\"\n        if key not in self:\n            return default\n        value = self[key]\n        if isinstance(value, bool):\n            return value\n        if isinstance(value, int) and value in (0, 1):\n            return bool(value)\n        if isinstance(value, str):\n            v = value.strip().lower()\n            if v in (\"1\", \"true\", \"yes\", \"on\"):\n                return True\n            if v in (\"0\", \"false\", \"no\", \"off\", \"\"):\n                return False\n        raise ValueError(f\"Config value {key!r} is not a boolean: {value!r}\")\n\n    def __repr__(self) -> str:"}],
        "hidden_tests": {"test_hidden.py": '''import pytest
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
'''},
    },
    # ------------------------------------------------------------------ flask: refactor + understanding
    {
        "id": "flask-ref-split-blueprint-path", "repo": "flask", "kind": "refactor", "difficulty": "medium",
        "prompt": "Make the private helper `_split_blueprint_path` (in `flask.helpers`) public as `split_blueprint_path`. "
                  "Rename the definition and update every import and call site in `src/` and `tests/`. Do not keep an alias: "
                  "the old name must not appear anywhere in `src/` or `tests/` afterwards. Behavior must not change.",
        "setup": [],
        "reference": [{"rename": "_split_blueprint_path", "to": "split_blueprint_path", "paths": ["src", "tests"]}],
        "static": [{"absent": r"\b_split_blueprint_path\b", "paths": ["src", "tests"]}],
        "hidden_tests": {"test_hidden.py": '''from flask import Blueprint, Flask, request
from flask.helpers import split_blueprint_path


def test_split():
    assert split_blueprint_path("a.b.c") == ["a.b.c", "a.b", "a"]


def test_nested_blueprints_request():
    app = Flask("t")
    parent, child = Blueprint("parent", "t"), Blueprint("child", "t")

    @child.route("/x")
    def x():
        return ",".join(request.blueprints)

    parent.register_blueprint(child, url_prefix="/c")
    app.register_blueprint(parent, url_prefix="/p")
    assert app.test_client().get("/p/c/x").data == b"parent.child,parent"
'''},
    },
    {
        "id": "flask-q-ensure-sync-callers", "repo": "flask", "kind": "question", "difficulty": "medium",
        "prompt": "Code-understanding question (do not modify any source file). List every function or method in "
                  "`src/flask/` that directly calls `ensure_sync` (i.e. contains a call expression `....ensure_sync(...)`).",
        "setup": [], "reference": [],
        "answer": "COMPUTED",  # filled by build_tasks from the ast index + grep, then hand-verified (see task.json)
        "answer_symbol": {"name": "ensure_sync", "paths": ["src/flask"]},
        "hidden_tests": {},
    },
    # ------------------------------------------------------------------ django
    {
        "id": "dj-bug-int-to-base36", "repo": "django", "kind": "bugfix", "difficulty": "medium",
        "prompt": "Password-reset links for users whose primary key is 36 or larger never validate. The root cause is in "
                  "the base-36 conversion helpers in Django's utilities: converting an integer to base 36 and back does not "
                  "return the original integer (e.g. 1000). Find and fix the bug.",
        "setup": [{"file": "django/utils/http.py", "old": "        b36 = char_set[n] + b36\n", "new": "        b36 = b36 + char_set[n]\n"}],
        "reference": [{"file": "django/utils/http.py", "old": "        b36 = b36 + char_set[n]\n", "new": "        b36 = char_set[n] + b36\n"}],
        "hidden_tests": {"test_hidden.py": '''from django.utils.http import base36_to_int, int_to_base36


def test_values():
    assert int_to_base36(1000) == "rs"
    assert int_to_base36(35) == "z"


def test_roundtrip():
    for i in list(range(0, 2000, 7)) + [2**40, 2**63 - 1]:
        assert base36_to_int(int_to_base36(i)) == i
'''},
    },
    {
        "id": "dj-bug-get-text-list", "repo": "django", "kind": "bugfix", "difficulty": "easy",
        "prompt": "`django.utils.text.get_text_list` drops an element for lists of three or more items: "
                  "`get_text_list(['a', 'b', 'c'], 'and')` should return `'a, b and c'`. Find and fix the bug.",
        "setup": [{"file": "django/utils/text.py", "old": "        _(\", \").join(str(i) for i in list_[:-1]),",
                   "new": "        _(\", \").join(str(i) for i in list_[1:-1]),"}],
        "reference": [{"file": "django/utils/text.py", "old": "        _(\", \").join(str(i) for i in list_[1:-1]),",
                       "new": "        _(\", \").join(str(i) for i in list_[:-1]),"}],
        "hidden_tests": {"conftest.py": DJANGO_CONF, "test_hidden.py": '''from django.utils.text import get_text_list


def test_get_text_list():
    assert get_text_list(["a", "b", "c", "d"]) == "a, b, c or d"
    assert get_text_list(["a", "b", "c"], "and") == "a, b and c"
    assert get_text_list(["a", "b"], "and") == "a and b"
    assert get_text_list(["a"]) == "a"
    assert get_text_list([]) == ""
'''},
    },
    {
        "id": "dj-feat-slugify-separator", "repo": "django", "kind": "feature", "difficulty": "easy",
        "prompt": "Add a keyword argument `separator` (default `'-'`) to `django.utils.text.slugify`. Runs of whitespace "
                  "and dashes are collapsed into a single `separator`, and leading/trailing separators, dashes and "
                  "underscores are stripped. Existing behavior with the default must not change. Example: "
                  "`slugify(' Hello  World! ', separator='_')` -> `'hello_world'`.",
        "setup": [],
        "reference": [
            {"file": "django/utils/text.py", "old": "def slugify(value, allow_unicode=False):",
             "new": "def slugify(value, allow_unicode=False, separator=\"-\"):"},
            {"file": "django/utils/text.py", "old": "    return re.sub(r\"[-\\s]+\", \"-\", value).strip(\"-_\")",
             "new": "    return re.sub(r\"[-\\s]+\", separator, value).strip(\"-_\" + separator)"},
        ],
        "hidden_tests": {"test_hidden.py": '''from django.utils.text import slugify


def test_default_unchanged():
    assert slugify(" Jack & Jill like numbers 1,2,3 and 4 and silly characters ?%.$!/") == \\
        "jack-jill-like-numbers-123-and-4-and-silly-characters"


def test_separator():
    assert slugify(" Hello  World! ", separator="_") == "hello_world"
    assert slugify("a - b", separator=".") == "a.b"
    assert slugify("--x--", separator="+") == "x"
'''},
    },
    {
        "id": "dj-ref-escape-leading-slashes", "repo": "django", "kind": "refactor", "difficulty": "medium",
        "prompt": "Rename `django.utils.http.escape_leading_slashes` to `escape_double_leading_slashes`. Update the "
                  "definition and every import / call site in `django/` and `tests/`. Do not keep an alias: the old name must "
                  "not appear anywhere in `django/` or `tests/` afterwards. Behavior must not change.",
        "setup": [],
        "reference": [{"rename": "escape_leading_slashes", "to": "escape_double_leading_slashes", "paths": ["django", "tests"]}],
        "static": [{"absent": r"\bescape_leading_slashes\b", "paths": ["django", "tests"]}],
        "hidden_tests": {"conftest.py": DJANGO_CONF, "test_hidden.py": '''import importlib

from django.utils.http import escape_double_leading_slashes


def test_behavior():
    assert escape_double_leading_slashes("//evil.test/x") == "/%2Fevil.test/x"
    assert escape_double_leading_slashes("/ok") == "/ok"


def test_importers_still_import():
    importlib.import_module("django.middleware.common")
    importlib.import_module("django.urls.resolvers")
'''},
    },
    {
        "id": "dj-q-truncate-name-callers", "repo": "django", "kind": "question", "difficulty": "hard",
        "prompt": "Code-understanding question (do not modify any source file). List every function or method in the "
                  "`django/` package (exclude `tests/`) that directly calls `truncate_name` (from "
                  "`django.db.backends.utils`), whether called as `truncate_name(...)` or `utils.truncate_name(...)`.",
        "setup": [], "reference": [],
        "answer": "COMPUTED",
        "answer_symbol": {"name": "truncate_name", "paths": ["django"]},
        "hidden_tests": {},
    },
]

# Per-trial caps (builder's call; identical for both arms, enforced post-hoc: exceeding => FAIL).
CAPS = {"max_tool_calls": 40, "max_wall_s": 900}
