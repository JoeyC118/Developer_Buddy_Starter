from personal_tests.duplicate_finder import has_duplicates


def test_empty_list_has_no_duplicates():
    assert has_duplicates([]) is False


def test_all_different_values():
    assert has_duplicates([3, 1, 4, 5, 9]) is False


def test_repeated_value_is_found():
    assert has_duplicates([3, 1, 4, 1, 5]) is True


def test_repeated_text_is_found():
    assert has_duplicates(["a", "b", "a"]) is True