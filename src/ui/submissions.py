"""Name normalized submission types exchanged by UI event sources

Constants:
    SUBMIT_USER - Identifies a normal user-message submission
    SUBMIT_SLASH - Identifies a slash-command submission
    SUBMIT_EOF - Identifies an end-of-input submission
    SUBMIT_INTERRUPT - Identifies an interrupt submission
    SUBMIT_BG_RESUME - Identifies a background-task resume submission
    SUBMIT_TG - Identifies a remote-message submission
"""

from __future__ import annotations

SUBMIT_USER = "user"
SUBMIT_SLASH = "slash"
SUBMIT_EOF = "eof"
SUBMIT_INTERRUPT = "interrupt"
SUBMIT_BG_RESUME = "bg_resume"
SUBMIT_TG = "tg"
