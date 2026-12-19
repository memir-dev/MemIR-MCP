from flask import Blueprint, Flask, request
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
