`django.utils.text.get_text_list` drops an element for lists of three or more items: `get_text_list(['a', 'b', 'c'], 'and')` should return `'a, b and c'`. Find and fix the bug.
