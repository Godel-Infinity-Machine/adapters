"""Opt-in submission clarification shared by the two offline paths."""

import os

VARIANT = os.getenv("CME_WORDING", "original")
if VARIANT not in {"original", "clarified"}:
    raise ValueError("Unknown wording variant")
SUFFIX = "" if VARIANT == "original" else "-clarified"
ANCHOR = "Use these files if the prompt gives a conflicting count.\n"
NOTE = (
    'For this run, "Print ONLY" specifies the format of the answer.\n'
    "Only the file `/workspace/answer.json` is graded. Printing the answer or\n"
    "returning it in chat does not submit it.\n"
)


def clarify(text):
    before, marker, after = text.partition("## Harbor submission\n")
    if not marker or after.count(ANCHOR) != 1 or NOTE in text:
        raise ValueError("Unexpected submission template")
    return before + marker + after.replace(ANCHOR, ANCHOR + NOTE)
