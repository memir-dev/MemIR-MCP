from django.utils.text import slugify


def test_default_unchanged():
    assert slugify(" Jack & Jill like numbers 1,2,3 and 4 and silly characters ?%.$!/") == \
        "jack-jill-like-numbers-123-and-4-and-silly-characters"


def test_separator():
    assert slugify(" Hello  World! ", separator="_") == "hello_world"
    assert slugify("a - b", separator=".") == "a.b"
    assert slugify("--x--", separator="+") == "x"
