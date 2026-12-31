"""Cloze markup, compared with what Anki itself recognizes."""

import pytest

from src.cloze import clean_cloze_formatting
from src.cloze import has_cloze_deletion
from src.cloze import normalize_cloze_markup

CASES = [
    # text, is a cloze, text without markup
    ("The {{c1::sun}} is a {{c2::star::kind}}", True, "The sun is a star"),
    (r"{{c1::\frac{a}{b}}}", True, r"\frac{a}{b}"),
    (r"{{c1::\(x^{2}\)::hint {h}}} end", True, r"\(x^{2}\) end"),
    ("{{c1::a {{c2::b::hint}} c}}", True, "a b c"),
    ("{{c1::x}} {{c2::open", True, "x {{c2::open"),
    ("{{c12::x}}", True, "x"),
    ("{{c1::two\nlines}}", True, "two\nlines"),
    ("{{c1::open", False, "{{c1::open"),
    ("{{c1:x}}", False, "{{c1:x}}"),
    ("{{x}} }}", False, "{{x}} }}"),
    ("no cloze", False, "no cloze"),
    ("", False, ""),
]


@pytest.mark.unit
@pytest.mark.parametrize(("text", "is_cloze", "clean"), CASES)
def test_detection_and_cleaning(text, is_cloze, clean):
    assert has_cloze_deletion(text) is is_cloze
    assert clean_cloze_formatting(text) == clean


@pytest.mark.integration
@pytest.mark.parametrize(("text", "is_cloze", "_"), CASES)
def test_anki_agrees(col, text, is_cloze, _):
    note = col.new_note(col.models.by_name("Cloze"))
    note.fields[0] = text

    assert bool(note.cloze_numbers_in_fields()) is is_cloze


@pytest.mark.unit
def test_unusual_markup():
    assert has_cloze_deletion("{{C1::x}}")
    assert has_cloze_deletion("{{c1,2::x}}")
    assert clean_cloze_formatting("{{C1::x}} {{c1,2::y}}") == "x y"
    assert clean_cloze_formatting("{{c1::a} b}}") == "a} b"
    assert normalize_cloze_markup("{{C1::X}} {{C2::Y}}") == "{{c1::X}} {{c2::Y}}"
    assert has_cloze_deletion(None) is False
