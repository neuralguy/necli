"""Build prompts for model-assisted persistent memory operations

Functions:
    build_memory_cleanup_prompt - Builds the catalog consolidation request
"""


def build_memory_cleanup_prompt(catalog: str) -> str:
    """Build the catalog consolidation request"""
    return (
        "Audit this long-term memory catalog. Consolidate semantic duplicates, "
        "update records whose replacement is unambiguous, and delete only clearly "
        "obsolete records. Never delete or merge away a pinned record. Prefer ignore "
        "when uncertain. Do not invent new facts. Return only a JSON array using "
        "actions update, merge, delete, or ignore. update needs target/scope/type/body; "
        "merge needs target/sources/scope/type/body; delete needs target/scope. "
        "All sources of one merge must have the same scope\n\n"
        f"CATALOG:\n{catalog}"
    )
