#!/usr/bin/env python3
"""
Allow running refchecker as a module: python -m refchecker

This provides a clean entry point without import collision issues.
"""

import sys

from .core.refchecker import main

if __name__ == "__main__":
    # Propagate main()'s return value as the process exit code (non-zero on failure).
    sys.exit(main())
