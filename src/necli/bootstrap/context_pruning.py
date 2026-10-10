from __future__ import annotations

from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.core.ports.settings import SettingsPort


def make_prune_options(*, settings: SettingsPort, session):
    """Build a request-time policy for one conversation, without global config reads."""

    def read(key: str, default):
        return settings.get(key=key, default=default)

    def applies(key: str, capabilities: ModelCapabilities | None) -> tuple[bool, str]:
        profile = str(read(f"{key}_mode", read("autoprune_mode", "all"))).lower()
        if profile not in ("all", "no_cache"):
            profile = "all"
        eligible = profile == "all" or (
            capabilities is not None and capabilities.prompt_cache == PromptCacheCapability.NONE
        )
        return eligible, profile

    def profile_value(profile: str, key: str, default):
        shared = read(key, default)
        return read(f"autoprune_{profile}_{key.removeprefix('autoprune_')}", shared)

    def options(*, capabilities: ModelCapabilities | None) -> dict:
        if not read("autoprune_enabled", True):
            return {}

        dedup_eligible, dedup_profile = applies("autoprune_file_dedup", capabilities)
        fold_eligible, fold_profile = applies("autoprune_tool_folding", capabilities)
        compact_eligible, compact_profile = applies("autoprune_context_compaction", capabilities)
        dedup = dedup_eligible and bool(profile_value(dedup_profile, "autoprune_file_dedup", True))
        folding = fold_eligible and bool(
            profile_value(fold_profile, "autoprune_tool_folding", True)
        )
        compaction = compact_eligible and bool(
            profile_value(compact_profile, "autoprune_context_compaction", True)
        )

        if not (dedup or folding or compaction):
            return {}

        # Preserve the prompt cache on short conversations. The pruner itself
        # performs its more precise size calculation before mass compaction.
        minimum = max(
            1, int(profile_value(compact_profile, "autoprune_min_context_tokens", 100_000))
        )
        estimated_tokens = sum(len(str(message.content)) for message in session.messages) // 4
        age_eviction = compaction and estimated_tokens >= minimum
        recent = max(0, int(profile_value(compact_profile, "autoprune_keep_recent_rounds", 10)))
        return {
            "age_eviction": age_eviction,
            "tool_fold_rounds": max(
                1, int(profile_value(fold_profile, "autoprune_tool_fold_rounds", 5))
            )
            if folding
            else 0,
            "enable_range_dedup": dedup,
            "keep_recent_rounds": recent,
            "min_context_tokens": minimum,
        }

    return options
