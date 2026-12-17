pub const HELPER_ACTIONS: &[&str] = &[
    "compress",
    "autoprune",
    "recap",
    "poke",
    "reflect",
    "insights",
];

pub type AutoPruneOption = (&'static str, &'static str, &'static str, i64, Option<i64>);
pub type AutoPruneFeature = (
    &'static str,
    &'static str,
    &'static str,
    &'static [AutoPruneOption],
);
pub const AUTOPRUNE_FEATURES: &[AutoPruneFeature] = &[
    (
        "autoprune_file_dedup",
        "autoprune.file_dedup",
        "autoprune.file_dedup_hint",
        &[],
    ),
    (
        "autoprune_tool_folding",
        "autoprune.tool_folding",
        "autoprune.tool_folding_hint",
        &[(
            "autoprune_tool_fold_rounds",
            "autoprune.tool_fold_rounds",
            "autoprune.tool_fold_rounds_hint",
            5,
            None,
        )],
    ),
    (
        "autoprune_context_compaction",
        "autoprune.context_compaction",
        "autoprune.context_compaction_hint",
        &[
            (
                "autoprune_keep_recent_rounds",
                "autoprune.keep_recent_rounds",
                "autoprune.keep_recent_rounds_hint",
                10,
                None,
            ),
            (
                "autoprune_min_context_tokens",
                "autoprune.min_context_tokens",
                "autoprune.min_context_tokens_hint",
                100_000,
                None,
            ),
        ],
    ),
    (
        "autoprune_safety_compress",
        "autoprune.safety_compress",
        "autoprune.safety_compress_hint",
        &[
            (
                "autoprune_compress_every_rounds",
                "autoprune.compress_every_rounds",
                "autoprune.compress_every_rounds_hint",
                10,
                None,
            ),
            (
                "autoprune_compress_at_tokens",
                "autoprune.compress_at_tokens",
                "autoprune.compress_at_tokens_hint",
                200_000,
                None,
            ),
            (
                "autoprune_safety_percent",
                "autoprune.safety_percent",
                "autoprune.safety_percent_hint",
                90,
                Some(100),
            ),
        ],
    ),
];
