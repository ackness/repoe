"""Run the selected release command from this checkout under Python isolated mode."""

from importlib import import_module
from pathlib import Path
import sys


if __name__ == "__main__":
    if not sys.flags.isolated:
        sys.exit("Run release commands through mise (Python -I).")
    # A shared editable venv can point to another worktree. Only trust this script's checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    modules = {
        "facts:extract": "facts_extract",
        "facts:publish": "facts_publish",
        "facts:dispatch": "dispatch",
        "china-text:publish": "china_text",
        "art:extract": "art_extract",
    }
    command, *args = sys.argv[1:]
    import_module(f"RePoE.release.{modules[command]}").main(args)
