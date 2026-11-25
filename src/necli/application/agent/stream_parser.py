import re

from necli.application.planning.service import strip_plan_progress


def _clean_display_text(text: str) -> str:
    """Strip plan progress and collapse blank runs in displayed completion text"""
    if "Plan [" in text:
        text = strip_plan_progress(text=text)

    # Matches three or more consecutive newline characters
    return re.sub(pattern=r"\n{3,}", repl="\n\n", string=text).strip()
