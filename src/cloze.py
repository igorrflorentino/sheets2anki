"""Detection and removal of Anki cloze markup such as ``{{c1::answer::hint}}``."""

import re

# Newer Anki versions also accept several numbers in one cloze: {{c1,2::answer}}.
_OPEN = re.compile(r"\{\{c(\d+(?:,\d+)*)::", re.IGNORECASE)
_TOKEN = re.compile(r"\{\{c\d+(?:,\d+)*::|\}\}", re.IGNORECASE)


def has_cloze_deletion(text: str | None) -> bool:
    """
    Checks whether a text contains a complete cloze.

    Like Anki, only counts a cloze that is closed. Braces inside it (LaTeX) are fine.
    """
    depth = 0
    for token in _TOKEN.finditer(text or ""):
        if token.group() != "}}":
            depth += 1
        elif depth == 1:
            return True
        elif depth:
            depth -= 1
    return False


def normalize_cloze_markup(text: str) -> str:
    """Writes ``{{C1::`` as ``{{c1::``, the only form Anki recognizes."""
    return _OPEN.sub(lambda match: match.group().lower(), text)


def _closing(text: str, start: int) -> int:
    """
    Returns the position of the ``}}`` that closes a cloze whose content is at ``start``.

    In ``{{c1::\\frac{a}{b}}}`` the first ``}`` of the run belongs to the LaTeX, so
    braces opened inside the cloze are matched first. Returns -1 if it never closes.
    """
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            if depth == 0 and text.startswith("}}", i):
                return i
            depth = max(0, depth - 1)
    return text.find("}}", start)


def clean_cloze_formatting(text: str) -> str:
    """Replaces each cloze by its content: ``{{c1::World::hint}}`` becomes ``World``."""
    parts = []
    position = 0
    while match := _OPEN.search(text, position):
        end = _closing(text, match.end())
        if end < 0:
            break
        content = clean_cloze_formatting(text[match.end() : end]).split("::", 1)[0]
        parts += [text[position : match.start()], content]
        position = end + 2
    return "".join(parts) + text[position:]
