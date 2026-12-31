"""Facade: spreadsheet parsing and note synchronization under their historical name.

The code lives in ``sheet_url`` (links and downloads), ``remote_deck`` (parsing, tags),
``cloze`` and ``note_sync`` (creating, updating and removing notes).
"""

from .cloze import clean_cloze_formatting  # noqa: F401
from .cloze import has_cloze_deletion  # noqa: F401
from .note_sync import create_or_update_notes  # noqa: F401
from .note_sync import extract_student_from_student_note_id  # noqa: F401
from .remote_deck import RemoteDeck  # noqa: F401
from .remote_deck import build_remote_deck_from_tsv  # noqa: F401
from .remote_deck import create_tags_from_fields  # noqa: F401
from .remote_deck import getRemoteDeck  # noqa: F401
from .remote_deck import parse_tsv_data  # noqa: F401
from .sheet_url import RemoteDeckError  # noqa: F401
from .sheet_url import download_tsv_data  # noqa: F401
