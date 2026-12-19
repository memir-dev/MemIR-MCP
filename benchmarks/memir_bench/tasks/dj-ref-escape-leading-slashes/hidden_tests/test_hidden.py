import importlib

from django.utils.http import escape_double_leading_slashes


def test_behavior():
    assert escape_double_leading_slashes("//evil.test/x") == "/%2Fevil.test/x"
    assert escape_double_leading_slashes("/ok") == "/ok"


def test_importers_still_import():
    importlib.import_module("django.middleware.common")
    importlib.import_module("django.urls.resolvers")
