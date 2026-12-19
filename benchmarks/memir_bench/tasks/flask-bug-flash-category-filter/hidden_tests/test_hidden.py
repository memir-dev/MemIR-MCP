from flask import Flask, flash, get_flashed_messages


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
