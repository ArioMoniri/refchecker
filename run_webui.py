#!/usr/bin/env python3
"""
Main entry point for RefChecker Web UI

This script starts the FastAPI backend server for the RefChecker Web UI.
It takes the options of the installed ``refchecker-webui`` command.

Usage:
    python run_webui.py [--host HOST] [--port PORT]

The frontend (if installed separately) should be started with:
    cd web-ui && npm run dev
"""

import os
import sys

# Add the src directory to Python path so refchecker package can be found
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))

from backend.cli import run

if __name__ == "__main__":
    run()
