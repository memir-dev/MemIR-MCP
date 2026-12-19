from django.utils.text import get_text_list


def test_get_text_list():
    assert get_text_list(["a", "b", "c", "d"]) == "a, b, c or d"
    assert get_text_list(["a", "b", "c"], "and") == "a, b and c"
    assert get_text_list(["a", "b"], "and") == "a and b"
    assert get_text_list(["a"]) == "a"
    assert get_text_list([]) == ""
