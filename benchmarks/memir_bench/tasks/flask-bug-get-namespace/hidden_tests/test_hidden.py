from flask import Flask


def test_get_namespace():
    app = Flask("t")
    app.config.update(IMAGE_STORE_TYPE="fs", IMAGE_STORE_PATH="/x", OTHER=1)
    assert app.config.get_namespace("IMAGE_STORE_") == {"type": "fs", "path": "/x"}
    assert app.config.get_namespace("IMAGE_STORE_", lowercase=False) == {"TYPE": "fs", "PATH": "/x"}
    assert app.config.get_namespace("IMAGE_STORE_", trim_namespace=False) == {"image_store_type": "fs", "image_store_path": "/x"}
