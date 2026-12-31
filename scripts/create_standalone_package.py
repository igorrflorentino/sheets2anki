#!/usr/bin/env python3
"""Builds the package to install from a file: build/sheets2anki-standalone.ankiaddon"""

import sys

from build_packages import main

if __name__ == "__main__":
    sys.exit(main(["standalone", *sys.argv[1:]]))
