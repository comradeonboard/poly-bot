"""Append an entry to README.md's Update Log without deleting earlier entries.

The previous newest entry is marked `(previous)` instead of being removed.
Used by .github/workflows/changelog.yml on every push, and safe to run by hand:

    UPDATE_MESSAGE="My change" UPDATE_NOTES="- did a thing" python scripts/log-update.py
"""
from __future__ import annotations

import datetime
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
HEADING = "## Update Log"


def main() -> None:
    text = README.read_text()
    message = os.getenv("UPDATE_MESSAGE", "Manual update").strip() or "Manual update"
    notes = os.getenv("UPDATE_NOTES", "").strip() or "- See commit history for details."
    date = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

    entry = f"### {date} — {message}\n\n{notes}\n\n"

    if HEADING not in text:
        README.write_text(text.rstrip() + f"\n\n{HEADING}\n\n{entry}")
        return

    start = text.index(HEADING) + len(HEADING)
    remainder = text[start:]
    next_heading = None
    for i, line in enumerate(remainder.splitlines(keepends=True)):
        if line.startswith("## ") and not line.startswith("### "):
            next_heading = i
            break
    offset = 0
    if next_heading is not None:
        lines = remainder.splitlines(keepends=True)
        offset = sum(len(line) for line in lines[:next_heading])
    end = start + offset if next_heading is not None else len(text)

    section = text[start:end]
    lines = section.splitlines()
    first_entry = next((i for i, line in enumerate(lines) if line.startswith("### ")), None)
    if first_entry is None:
        section = "\n" + entry + section.lstrip("\n")
    else:
        if "(previous)" not in lines[first_entry]:
            lines[first_entry] = f"{lines[first_entry]} (previous)"
        lines[first_entry:first_entry] = entry.rstrip("\n").split("\n") + [""]
        section = "\n".join(lines)
        if not section.endswith("\n"):
            section += "\n"
    README.write_text(text[:start] + section + text[end:])


if __name__ == "__main__":
    main()
