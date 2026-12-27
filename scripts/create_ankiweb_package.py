#!/usr/bin/env python3
"""Builds the package to upload to AnkiWeb: build/sheets2anki.ankiaddon"""

import sys

from build_packages import main

if __name__ == "__main__":
    sys.exit(main(["ankiweb", *sys.argv[1:]]))
