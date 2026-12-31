"""
Sheets2Anki: synchronizes flashcards from Google Sheets with Anki.

Anki imports this package when it starts. All logic is in ``src``.

Author: Igor Florentino
Email: igorlopesc@gmail.com
"""

from .src.menu import set_up

set_up(__name__)
