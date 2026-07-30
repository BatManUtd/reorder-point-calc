"""Make src/ importable for tests without installing the package."""
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC = os.path.join(PROJECT_ROOT, "src")
EXAMPLES = os.path.join(PROJECT_ROOT, "examples")

if SRC not in sys.path:
    sys.path.insert(0, SRC)
