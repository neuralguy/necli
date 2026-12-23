use super::diagnostics::{emit, span};
use crate::core::{
    model_mapper::truthy,
    models::{
        effects::ContextRetention,
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage, HumanMessage, ToolMessage},
        tools::ToolExecutionRecord,
    },
    ports::diagnostics::DiagnosticSink,
};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    sync::LazyLock,
};

pub fn _is_real_user(msg: &BaseMessage) -> bool {
    msg.role == HumanMessage::ROLE && !msg.additional_kwargs.get("synthetic").is_some_and(truthy)
}
pub const _MIN_EVICT_CHARS: i64 = 2000;
pub const _HARD_EVICT_ROUNDS: i64 = 10;
pub const _MIN_COMPACTION_TOKENS: i64 = 100_000;
pub const _EVICT_MARKER: &str = "[Tool output";
pub const _LEGACY_EVICT_MARKER: &str = "[content evicted to save tokens";
pub const _EOF_SENTINEL: i64 = 1_000_000_000;
const LATER_WRITE: &str = "file modified in later round";
const LATER_READ: &str = "superseded by a later read of the same file";
const RANGE_DEDUP: &str = "range already read earlier (dedup)";
const OUTDATED: &str = "[Tool output is outdated. Re-read the file if needed.]";
const OMITTED_READ: &str = "[Tool output omitted to save tokens. Re-read the file if needed.]";
const OMITTED_TOOL: &str = "[Tool output omitted to save tokens. Re-run the tool if needed.]";

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(default, deny_unknown_fields)]
pub struct PruneOptions {
    pub age_eviction: bool,
    pub tool_fold_rounds: i64,
    pub enable_range_dedup: bool,
    pub keep_recent_rounds: i64,
    pub min_context_tokens: i64,
}
impl Default for PruneOptions {
    fn default() -> Self {
        Self {
            age_eviction: true,
            tool_fold_rounds: 0,
            enable_range_dedup: true,
            keep_recent_rounds: 10,
            min_context_tokens: _MIN_COMPACTION_TOKENS,
        }
    }
}

pub fn _share_threshold(est_tokens: i64) -> Option<f64> {
    if est_tokens < _MIN_COMPACTION_TOKENS {
        None
    } else if est_tokens < 200_000 {
        Some(0.7)
    } else if est_tokens < 500_000 {
        Some(0.6)
    } else {
        Some(0.55)
    }
}
fn live_content(msg: &BaseMessage) -> Option<&str> {
    _get_text_content(msg)
        .filter(|s| !s.contains(_EVICT_MARKER) && !s.contains(_LEGACY_EVICT_MARKER))
}
pub fn _old_uncompressed_tool_chars(
    messages: &[BaseMessage],
    keep_recent_rounds: i64,
    native_rounds: &Rounds,
    total_chars: i64,
) -> (i64, i64) {
    let cutoff = native_rounds_current(messages) - keep_recent_rounds.max(0);
    let old = messages
        .iter()
        .filter(|m| {
            m.role == ToolMessage::ROLE
                && native_rounds
                    .get(&m.tool_call_id)
                    .is_some_and(|r| *r <= cutoff)
        })
        .filter_map(live_content)
        .map(|s| s.chars().count() as i64)
        .sum();
    (old, total_chars)
}
pub fn native_rounds_current(messages: &[BaseMessage]) -> i64 {
    messages.iter().filter(|m| _is_real_user(m)).count() as i64
}
pub fn _get_text_content(msg: &BaseMessage) -> Option<&str> {
    msg.content.as_str()
}
pub fn _set_text_content(msg: &BaseMessage, new_text: &str) -> Result<BaseMessage, String> {
    let mut result = BaseMessage::new(new_text);
    result.role = msg.role.clone();
    result.additional_kwargs = msg.additional_kwargs.clone();
    if let Some(serialized) = result
        .additional_kwargs
        .get_mut("execution_record")
        .filter(|v| !v.is_null())
    {
        let inner = serialized
            .get_mut("result")
            .and_then(Value::as_object_mut)
            .ok_or("missing execution record result")?;
        inner.insert("output".into(), new_text.into());
        if !inner
            .get("model_output")
            .ok_or("missing model_output")?
            .is_null()
        {
            inner.insert("model_output".into(), new_text.into());
        }
    }
    if msg.role == ToolMessage::ROLE {
        result.tool_call_id = msg.tool_call_id.clone();
        result.name = msg.name.clone();
    } else if msg.role == AIMessage::ROLE && !msg.tool_calls.is_empty() {
        result.tool_calls = msg.tool_calls.clone();
    }
    Ok(result)
}
pub type Rounds = HashMap<String, i64>;
pub type BlockRange = (i64, i64);
pub type ReadRanges = HashMap<String, Vec<(i64, BlockRange)>>;
#[derive(Default, Debug)]
pub struct _NativeScan {
    pub current_round: i64,
    pub read_ranges: ReadRanges,
    pub read_rounds: Rounds,
    pub rounds: Rounds,
    pub total_chars: i64,
    pub write_rounds: Rounds,
}
fn execution_record(msg: &BaseMessage) -> Result<Option<ToolExecutionRecord>, String> {
    msg.additional_kwargs
        .get("execution_record")
        .filter(|r| truthy(r))
        .map(|r| ToolExecutionRecord::from_dict(r.as_object().ok_or("invalid execution record")?))
        .transpose()
}
pub fn _scan_native_messages(
    messages: &[BaseMessage],
    collect_ranges: bool,
) -> Result<_NativeScan, String> {
    let mut scan = _NativeScan {
        current_round: native_rounds_current(messages),
        ..Default::default()
    };
    let mut round = 0;
    for msg in messages {
        if _is_real_user(msg) {
            round += 1;
        }
        if let Some(content) = _get_text_content(msg) {
            scan.total_chars += content.chars().count() as i64;
        }
        if msg.role != ToolMessage::ROLE {
            continue;
        }
        scan.rounds.insert(msg.tool_call_id.clone(), round);
        let Some(record) = execution_record(msg)? else {
            continue;
        };
        if !record.call.id.is_empty() {
            scan.rounds.insert(record.call.id, round);
        }
        for effect in record.result.effects {
            if effect.kind == "read" {
                if !effect.resource.is_empty() {
                    scan.read_rounds.insert(effect.resource.clone(), round);
                }
                if let (true, Some(start)) = (collect_ranges, effect.start) {
                    scan.read_ranges
                        .entry(effect.resource)
                        .or_default()
                        .push((round, (start, effect.end.unwrap_or(_EOF_SENTINEL))));
                }
            } else if matches!(effect.kind.as_str(), "create" | "modify" | "delete")
                && !effect.resource.is_empty()
            {
                scan.write_rounds.insert(effect.resource, round);
            }
        }
    }
    Ok(scan)
}

/// Deduplicate only a fully covered range; leave partial overlaps intact.
pub fn _range_dedup_reason(
    paths: &[String],
    block_range: Option<BlockRange>,
    block_round: i64,
    read_ranges: &ReadRanges,
    write_rounds: &Rounds,
) -> Option<String> {
    if paths.is_empty() {
        return None;
    }
    let (start, end) = block_range?;
    for p in paths {
        if write_rounds.get(p).copied().unwrap_or(0) >= block_round {
            return None;
        }
        let mut covered = false;
        for &(round, (seen_start, seen_end)) in read_ranges.get(p).into_iter().flatten() {
            if round >= block_round {
                break;
            }
            covered = seen_start <= start
                && if end == _EOF_SENTINEL {
                    seen_end == _EOF_SENTINEL
                } else {
                    end <= seen_end
                };
            if covered {
                break;
            }
        }
        if !covered {
            return None;
        }
    }
    Some(RANGE_DEDUP.into())
}
fn age_reason(
    kind: &str,
    block_round: i64,
    current_round: i64,
    block_chars: i64,
    age_eviction: bool,
    keep_recent_rounds: i64,
    collapse_all: bool,
) -> Option<String> {
    if !age_eviction {
        return None;
    }
    let age = current_round - block_round;
    if collapse_all && age >= keep_recent_rounds {
        return Some(format!(
            "collapsed with old tool output mass ({age} rounds old)"
        ));
    }
    if age >= keep_recent_rounds && block_chars >= _MIN_EVICT_CHARS {
        return Some(format!("stale {kind} ({age} rounds old)"));
    }
    if age >= _HARD_EVICT_ROUNDS.max(keep_recent_rounds) {
        return Some(format!("very old {kind} ({age} rounds old)"));
    }
    None
}
#[allow(clippy::too_many_arguments)]
pub fn _should_evict(
    paths: &[String],
    block_round: i64,
    current_round: i64,
    block_chars: i64,
    write_rounds: &Rounds,
    read_rounds: &Rounds,
    age_eviction: bool,
    read_ranges: Option<&ReadRanges>,
    block_range: Option<BlockRange>,
    keep_recent_rounds: i64,
    collapse_all: bool,
) -> Option<String> {
    if paths.is_empty() {
        return None;
    }
    if paths
        .iter()
        .any(|p| write_rounds.get(p).copied().unwrap_or(0) > block_round)
    {
        return Some(LATER_WRITE.into());
    }
    if let (Some(ranges), Some((start, end))) = (read_ranges, block_range) {
        if paths.iter().all(|p| {
            ranges
                .get(p)
                .into_iter()
                .flatten()
                .any(|&(later, (a, b))| later > block_round && a <= start && b >= end)
        }) {
            return Some(LATER_READ.into());
        }
        if let Some(reason) =
            _range_dedup_reason(paths, block_range, block_round, ranges, write_rounds)
        {
            return Some(reason);
        }
    } else if paths
        .iter()
        .any(|p| read_rounds.get(p).copied().unwrap_or(0) > block_round)
    {
        return Some(LATER_READ.into());
    }
    age_reason(
        "read",
        block_round,
        current_round,
        block_chars,
        age_eviction,
        keep_recent_rounds,
        collapse_all,
    )
}
pub fn _should_evict_tool(
    block_round: i64,
    current_round: i64,
    block_chars: i64,
    age_eviction: bool,
    keep_recent_rounds: i64,
    collapse_all: bool,
) -> Option<String> {
    age_reason(
        "tool output",
        block_round,
        current_round,
        block_chars,
        age_eviction,
        keep_recent_rounds,
        collapse_all,
    )
}
pub fn _should_fold_tool(
    block_round: i64,
    current_round: i64,
    tool_fold_rounds: i64,
    keep_recent_rounds: i64,
) -> Option<String> {
    let age = current_round - block_round;
    (tool_fold_rounds > 0 && age >= tool_fold_rounds.max(keep_recent_rounds))
        .then(|| format!("tool output folded ({age} rounds old)"))
}
pub fn _runtime_results_summary(text: &str) -> String {
    static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<result\s+([^>]*)>").unwrap());
    static ATTR: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"([a-zA-Z_]\w*)="([^"]*)""#).unwrap());
    let mut items = vec![];
    for tag in TAG.captures_iter(text) {
        let attrs = ATTR
            .captures_iter(&tag[1])
            .map(|attr| {
                (
                    attr[1].to_owned(),
                    html_escape::decode_html_entities(&attr[2]).into_owned(),
                )
            })
            .collect::<HashMap<_, _>>();
        let get = |key: &str| attrs.get(key).map(String::as_str).filter(|v| !v.is_empty());
        let tool = get("tool").unwrap_or("tool");
        let command = get("command").unwrap_or(tool);
        let mut label = format!("{tool}: {command}");
        if let Some(code) = get("exit_code") {
            label.push_str(&format!(" exit_code={code}"))
        }
        items.push(label);
    }
    let count = items.len();
    if items.is_empty() {
        items.push("runtime tool results".into());
    }
    let mut summary = items.join("; ");
    if summary.chars().count() > 500 {
        summary = format!(
            "{}...",
            summary.chars().take(497).collect::<String>().trim_end()
        );
    }
    format!("<runtime_tool_results_summary count=\"{count}\" chars=\"{}\">{summary}</runtime_tool_results_summary>",text.chars().count())
}
/// Only changed entries are materialized during pruning. The invocation
/// already owns its working vector, so it can apply this plan in place.
pub(super) type PruneEdits = HashMap<usize, BaseMessage>;

fn copy_with_edits(messages: &[BaseMessage], mut edits: PruneEdits) -> Vec<BaseMessage> {
    if edits.is_empty() {
        return messages.to_vec();
    }
    messages
        .iter()
        .enumerate()
        .map(|(i, m)| edits.remove(&i).unwrap_or_else(|| m.clone()))
        .collect()
}

pub fn _prune_runtime_tool_results(
    messages: &[BaseMessage],
    keep_last: i64,
) -> Result<(Vec<BaseMessage>, i64, i64), String> {
    let mut edits = PruneEdits::new();
    let (blocks, saved) = runtime_result_edits(messages, keep_last, &mut edits)?;
    Ok((copy_with_edits(messages, edits), blocks, saved))
}

fn runtime_result_edits(
    messages: &[BaseMessage],
    keep_last: i64,
    edits: &mut PruneEdits,
) -> Result<(i64, i64), String> {
    let indices = messages
        .iter()
        .enumerate()
        .filter(|(_, m)| {
            m.role == HumanMessage::ROLE
                && m.additional_kwargs.get("synthetic").is_some_and(truthy)
                && _get_text_content(m)
                    .is_some_and(|s| s.trim_start().starts_with("<runtime_tool_results"))
        })
        .map(|(i, _)| i)
        .collect::<Vec<_>>();
    let (mut pruned, mut saved) = (0, 0);
    let n = if keep_last > 0 {
        indices.len().saturating_sub(keep_last as usize)
    } else {
        keep_last.unsigned_abs() as usize
    };
    for i in indices.into_iter().take(n) {
        let text = _get_text_content(&messages[i]).unwrap();
        if text.is_empty()
            || text
                .trim_start()
                .starts_with("<runtime_tool_results_summary")
        {
            continue;
        }
        let new_text = _runtime_results_summary(text);
        if new_text == text {
            continue;
        }
        edits.insert(i, _set_text_content(&messages[i], &new_text)?);
        pruned += 1;
        saved += text.chars().count() as i64 - new_text.chars().count() as i64;
    }
    Ok((pruned, saved))
}
fn feature_add(stats: &mut JsonMap, key: &str, blocks: i64, saved: i64) {
    let data = stats
        .entry(key)
        .or_insert_with(|| json!({"blocks":0,"saved_chars":0}));
    data["blocks"] = (data["blocks"].as_i64().unwrap() + blocks).into();
    data["saved_chars"] = (data["saved_chars"].as_i64().unwrap() + saved).into();
}
#[allow(clippy::too_many_arguments)]
pub fn _prune_native(
    messages: &[BaseMessage],
    scan: &_NativeScan,
    evicted_paths: &mut HashSet<String>,
    age_eviction: bool,
    read_ranges: Option<&ReadRanges>,
    tool_fold_rounds: i64,
    keep_recent_rounds: i64,
    collapse_all: bool,
) -> Result<(Vec<BaseMessage>, i64, i64, JsonMap), String> {
    let mut edits = PruneEdits::new();
    let (blocks, saved, features) = native_edits(
        messages,
        scan,
        evicted_paths,
        age_eviction,
        read_ranges,
        tool_fold_rounds,
        keep_recent_rounds,
        collapse_all,
        &mut edits,
    )?;
    Ok((copy_with_edits(messages, edits), blocks, saved, features))
}

#[allow(clippy::too_many_arguments)]
fn native_edits(
    messages: &[BaseMessage],
    scan: &_NativeScan,
    evicted_paths: &mut HashSet<String>,
    age_eviction: bool,
    read_ranges: Option<&ReadRanges>,
    tool_fold_rounds: i64,
    keep_recent_rounds: i64,
    collapse_all: bool,
    edits: &mut PruneEdits,
) -> Result<(i64, i64, JsonMap), String> {
    let (mut pruned, mut saved) = (0, 0);
    let mut features = JsonMap::new();
    for key in ["file_dedup", "tool_folding", "context_compaction"] {
        feature_add(&mut features, key, 0, 0);
    }
    for (i, msg) in messages.iter().enumerate() {
        if msg.role != ToolMessage::ROLE {
            continue;
        }
        let Some(content) = live_content(msg) else {
            continue;
        };
        let record = execution_record(msg)?;
        let Some(&round) = scan.rounds.get(&msg.tool_call_id) else {
            continue;
        };
        if msg.name == "skill" {
            continue;
        }
        let chars = content.chars().count() as i64;
        let evict_tool = || {
            _should_evict_tool(
                round,
                scan.current_round,
                chars,
                age_eviction,
                keep_recent_rounds,
                collapse_all,
            )
        };
        let mut feature = "context_compaction";
        let mut paths = Vec::new();
        let reason = if let Some(record) = record {
            if matches!(
                record.retention,
                ContextRetention::PERSISTENT | ContextRetention::EPHEMERAL
            ) {
                continue;
            }
            let reads = record
                .result
                .effects
                .iter()
                .filter(|e| e.kind == "read" && !e.resource.is_empty())
                .collect::<Vec<_>>();
            if let Some(first) = reads.first() {
                let range = first
                    .start
                    .map(|start| (start, first.end.unwrap_or(_EOF_SENTINEL)));
                paths = reads.iter().map(|e| e.resource.clone()).collect();
                let reason = _should_evict(
                    &paths,
                    round,
                    scan.current_round,
                    chars,
                    &scan.write_rounds,
                    &scan.read_rounds,
                    age_eviction,
                    read_ranges,
                    range,
                    keep_recent_rounds,
                    collapse_all,
                );
                if matches!(
                    reason.as_deref(),
                    Some(LATER_READ | LATER_WRITE | RANGE_DEDUP)
                ) {
                    feature = "file_dedup";
                }
                reason
            } else if age_eviction || tool_fold_rounds != 0 {
                if let Some(fold) = _should_fold_tool(
                    round,
                    scan.current_round,
                    tool_fold_rounds,
                    keep_recent_rounds,
                ) {
                    feature = "tool_folding";
                    Some(fold)
                } else {
                    evict_tool()
                }
            } else {
                None
            }
        } else {
            evict_tool()
        };
        let Some(reason) = reason else { continue };
        let replacement = if matches!(reason.as_str(), LATER_WRITE | LATER_READ) {
            OUTDATED
        } else if !paths.is_empty() {
            OMITTED_READ
        } else {
            OMITTED_TOOL
        };
        let difference = chars - replacement.chars().count() as i64;
        saved += difference;
        pruned += 1;
        feature_add(&mut features, feature, 1, difference);
        evicted_paths.extend(paths);
        edits.insert(i, _set_text_content(msg, replacement)?);
    }
    Ok((pruned, saved, features))
}
pub fn prune_messages(
    messages: &[BaseMessage],
    options: PruneOptions,
    diagnostics: &dyn DiagnosticSink,
) -> Result<(Vec<BaseMessage>, JsonMap), String> {
    let (edits, stats) = prune_edits(messages, options, diagnostics)?;
    Ok((copy_with_edits(messages, edits), stats))
}

pub(super) fn prune_edits(
    messages: &[BaseMessage],
    options: PruneOptions,
    diagnostics: &dyn DiagnosticSink,
) -> Result<(PruneEdits, JsonMap), String> {
    let mut edits = PruneEdits::new();
    let _span = span(
        diagnostics,
        "context.prune",
        json!({"message_count":messages.len()}).as_object(),
    );
    if messages.is_empty() {
        return Ok((
            edits,
            json!({"pruned_blocks":0,"saved_chars":0,"features":{}})
                .as_object()
                .unwrap()
                .clone(),
        ));
    }
    let scan = _scan_native_messages(messages, options.enable_range_dedup)?;
    let tokens = scan.total_chars / 4;
    let compaction = options.age_eviction && tokens >= options.min_context_tokens.max(1);
    let mut collapse_all = false;
    if let (true, Some(threshold)) = (compaction, _share_threshold(tokens)) {
        let (old, total) = _old_uncompressed_tool_chars(
            messages,
            options.keep_recent_rounds,
            &scan.rounds,
            scan.total_chars,
        );
        let share = old as f64 / total as f64;
        collapse_all = total > 0 && share >= threshold;
        if collapse_all {
            emit(diagnostics,"info","context.compaction",&format!("context.compaction: collapsing all old tool outputs (share={:.0}%, threshold={:.0}%, est_tokens={tokens})",share*100.,threshold*100.),
                json!({"share":share,"threshold":threshold,"est_tokens":tokens}).as_object());
        }
    }
    let (mut pruned, mut saved, mut features) = if scan.current_round <= 1 {
        (0, 0, JsonMap::new())
    } else {
        let ranges = options.enable_range_dedup.then_some(&scan.read_ranges);
        native_edits(
            messages,
            &scan,
            &mut HashSet::new(),
            compaction,
            ranges,
            options.tool_fold_rounds,
            options.keep_recent_rounds,
            collapse_all,
            &mut edits,
        )?
    };
    if compaction {
        // Native edits only touch tool messages; runtime summaries only
        // touch synthetic human messages. Both can read the original slice.
        let (blocks, chars) = runtime_result_edits(messages, 3, &mut edits)?;
        pruned += blocks;
        saved += chars;
        feature_add(&mut features, "context_compaction", blocks, chars);
    }
    features.retain(|_, values| values["blocks"] != 0);
    if scan.current_round > 1 {
        emit(
            diagnostics,
            "info",
            "context.prune.complete",
            "",
            json!({"pruned_blocks":pruned,"saved_chars":saved}).as_object(),
        );
    }
    Ok((
        edits,
        json!({"pruned_blocks":pruned,"saved_chars":saved,"features":features})
            .as_object()
            .unwrap()
            .clone(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::diagnostics::NullDiagnosticSink;
    #[test]
    fn old_legacy_outputs_preserve_message_identity_and_synthetic_rounds() {
        let mut synthetic = HumanMessage::new("notice");
        synthetic
            .additional_kwargs
            .insert("synthetic".into(), true.into());
        let messages = vec![
            HumanMessage::new("one").into(),
            ToolMessage::with_call("x".repeat(2200), "first", "shell").into(),
            synthetic.into(),
            HumanMessage::new("two").into(),
        ];
        let (result, stats) = prune_messages(
            &messages,
            PruneOptions {
                min_context_tokens: 1,
                keep_recent_rounds: 1,
                ..Default::default()
            },
            &NullDiagnosticSink,
        )
        .unwrap();
        assert_eq!(native_rounds_current(&messages), 2);
        assert_eq!(result[1].tool_call_id, "first");
        assert_eq!(result[1].content, OMITTED_TOOL);
        assert_eq!(stats["features"]["context_compaction"]["blocks"], 1);
        assert_eq!(messages[1].content.as_str().unwrap().len(), 2200);
        let (_, stats) =
            prune_messages(&result, PruneOptions::default(), &NullDiagnosticSink).unwrap();
        assert_eq!(stats["pruned_blocks"], 0);
    }
    #[test]
    fn sparse_edits_combine_native_and_runtime_pruning_without_touching_recent_messages() {
        let mut messages: Vec<BaseMessage> = vec![
            HumanMessage::new("one").into(),
            ToolMessage::with_call("x".repeat(2200), "old", "shell").into(),
        ];
        for i in 0..4 {
            let mut notice =
                HumanMessage::new(format!("<runtime_tool_results>{i}</runtime_tool_results>"));
            notice
                .additional_kwargs
                .insert("synthetic".into(), true.into());
            messages.push(notice.into());
        }
        messages.push(HumanMessage::new("two").into());
        let options = PruneOptions {
            min_context_tokens: 1,
            keep_recent_rounds: 1,
            ..Default::default()
        };
        let (edits, stats) = prune_edits(&messages, options, &NullDiagnosticSink).unwrap();
        assert_eq!(edits.len(), 2);
        assert_eq!(stats["pruned_blocks"], 2);
        assert_eq!(edits[&1].content, OMITTED_TOOL);
        assert!(edits[&2]
            .content
            .as_str()
            .unwrap()
            .starts_with("<runtime_tool_results_summary"));
        let (result, stats) = prune_messages(&messages, options, &NullDiagnosticSink).unwrap();
        assert_eq!(stats["features"]["context_compaction"]["blocks"], 2);
        assert_eq!(messages[1].content.as_str().unwrap().len(), 2200);
        assert_eq!(messages[3..], result[3..]);
        assert!(prune_edits(&result, options, &NullDiagnosticSink)
            .unwrap()
            .0
            .is_empty());
    }
    #[test]
    fn range_dedup_preserves_partial_overlap() {
        let ranges = HashMap::from([("a".into(), vec![(1, (5, 25)), (2, (12, 23))])]);
        let paths = ["a".to_owned()];
        assert!(_range_dedup_reason(&paths, Some((12, 23)), 2, &ranges, &HashMap::new()).is_some());
        assert!(_range_dedup_reason(&paths, Some((12, 26)), 2, &ranges, &HashMap::new()).is_none());
        assert!(_range_dedup_reason(
            &paths,
            Some((12, 23)),
            2,
            &ranges,
            &HashMap::from([("a".to_owned(), 2)])
        )
        .is_none());
    }
    #[test]
    fn summaries_unescape_before_counting_and_use_character_limits() {
        let text = r#"<runtime_tool_results><result tool="shell" command="a &amp; b" exit_code="0">Ω</result>"#;
        assert_eq!(
            _runtime_results_summary(text),
            format!(
                r#"<runtime_tool_results_summary count="1" chars="{}">shell: a & b exit_code=0</runtime_tool_results_summary>"#,
                text.chars().count()
            )
        );
    }
}
