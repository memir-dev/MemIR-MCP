from flask import Flask


def test_prefixed_env_case(monkeypatch):
    monkeypatch.setenv("FLASK_SECRET_KEY", "abc")
    monkeypatch.setenv("FLASK_DB__HOST", '"db.local"')
    app = Flask("t")
    app.config.from_prefixed_env()
    assert app.config["SECRET_KEY"] == "abc"
    assert app.config["DB"] == {"HOST": "db.local"}
    assert "secret_key" not in app.config
