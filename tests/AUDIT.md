# Test audit ledger

## Python behavioral cleanup, 2026-10-28

- Removed 36 empty, retired, source-inspection, import-only, or duplicate test modules from the active test tree. The originals were archived outside the repository
- Removed individual tests for the retired `/commit` command, obsolete `check_rounds` setting, deleted subagent `check` argument, no-assert probes, source-graph checks, and file-presence snapshots
- Kept observable behavior checks for model requests, tools, permissions, sessions, frontend actions, persistence, streaming, and subagent execution
- Repaired the terminal poll test to use the current `answer` result schema and supplied valid theme settings in the UI task-indicator fixture
- Updated marker classifications to remove references to retired modules and tests
- Verification: 45 focused tests passed, Ruff passed on edited test files, and the remaining Python tests collected successfully. This does not constitute a full-suite execution
- The repository currently ignores `tests/` in Git. Most local test-tree removals are therefore not represented by Git; do not mistake a clean Git status for an unchanged local test suite

### Follow-up behavioral audit

- Removed the remaining configuration import-only test module and nine import-only or obsolete dependency tests embedded in otherwise useful modules. The removed module is archived with the first batch
- Kept real platform-locking, file-reading, settings persistence, process/CLI, and provider error-behavior tests instead of deleting files based on names
- Repaired five stale UI expectations: theme-independent persistence checks, collapsed-block expansion hint, renderer callback signature, and explicit UI settings binding
- Reclassified active provider, settings, skills, and composition tests according to executed behavior, removing obsolete architecture-marker exceptions
- Current inventory: 399 Python test modules and 1,863 test functions. Parametrization expands them into 2,923 collected cases, of which two are excluded under `-m not live`
- Removed an exact duplicate model-resolution test module (`tests/commands/test_checkpoint35_model_catalog.py`); the identical behavioral test remains in `tests/commands/test_cli_model_resolution_contract.py` and passed independently
- Follow-up validation: 25 UI tests passed, 47 affected non-slow tests passed, six affected slow tests passed separately, and the retained model-resolution test passed. Ruff passed and collection completed without errors. No complete-suite runtime result is claimed

### Additional pruning of inert checks

- Removed the cold-process import inspection appended to the subagent read-model mutation test while preserving its assertions about cancellation and event revisions
- Removed two assertions about the absence of historical object attributes from otherwise functional agent iteration and archived subagent rendering tests
- Updated the archive rendering test to bind the production UI settings fixture and verify full tool output through the full log renderer, since the compact overlay intentionally omits that output
- Archived two unused historical JSON baselines from the test tree without modifying executable code
- Removed the subprocess probe for artificially missing Office parsers, since all of those parsers are declared required dependencies. Preserved real Excel workbook handling and unsupported-format rejection in `tests/tools/files/test_excel_reader.py`
- Repaired four parametrized patch-preview cases to use the actual run-bound UI settings adapter rather than a dictionary with the wrong `get` contract
- Verification: 23 agent/UI tests passed, followed by 25 file-patching/Excel tests passed. Ruff and Git whitespace checks passed. The remaining Python tests collect successfully: 397 modules, 1,841 functions, 2,893 parametrized cases, two deselected under `-m not live`. No full-suite execution result is claimed

### Retired-feature and source-scanner cleanup

- Archived the two obsolete persistent-memory feature test modules. Removed the stale memory-absence assertions from otherwise useful prompt-composition and CLI-routing tests
- Archived two presentation-copy snapshot modules that asserted the absence of decorative UI content and particular help-text words, without exercising a distinct user action
- Replaced the Insights report test's static file-existence assertions with its existing real HTML rendering and localization assertions
- Archived the no-longer-executed AST source ownership scanner. Updated `AGENTS.md` and `DOCS.md` to describe architecture as a documented review policy rather than falsely claiming active static enforcement
- Repaired the executable `/ui` menu test to inject the real UI configuration adapter instead of an incomplete settings fake
- Current inventory: 393 `test_*.py` modules, 1,836 test functions and 2,884 collected parametrized cases, with two filtered out under `-m not live`
- Validation: 98 focused tests passed, Ruff passed for the edited Python files, and the full collection was assembled successfully without running every test

---

This ledger records the test-module outcomes reported by the two completed audit waves and the current batch. “Retained” means behavioral coverage was kept; “renamed” records the reported old and current paths. Counts are included only where a result explicitly states them. A module audit is not a claim that every test passed.

## Current batch

### Agent and subagent tests

| Module outcome | Result |
|---|---|
| `tests/agent/test_architecture.py` → `tests/agent/test_agent_architecture.py` | Renamed; retained import-boundary, ownership/SCC and sandbox checks. Six slow-test node IDs and the architecture classification follow the new path in `tests/markers.py`. |
| `tests/agent/test_checkpoint87_proxy_retry.py` → `tests/agent/test_agent_response_continuation.py` | Renamed; retained response-continuation behavior. |
| `tests/agent/test_stage10_5_checkpoint26_main_tool_round.py` → `tests/agent/test_main_tool_round.py` | Renamed; retained main tool-round behavior. |
| `tests/agent/test_stage10_5_checkpoint26_stream_result_order.py` → `tests/agent/test_stream_result_order.py` | Renamed; retained stream-result ordering behavior. |
| `tests/agent/test_stage10_5_injection.py` → `tests/agent/test_agent_run_injection_and_lifecycle.py` | Renamed; retained injection/lifecycle behavior. The later provider/loop fixture repair added the missing scripted completion and result-recording contract; 11 tests passed with the auxiliary-model module. |
| `tests/agent/test_stage10_run_telemetry.py` → `tests/agent/test_run_telemetry.py` | Renamed; retained run telemetry behavior. |
| `tests/agent/test_stage10_telemetry.py` → `tests/agent/test_telemetry.py` | Renamed; retained turn telemetry behavior. |
| `tests/agent/test_stage3_tools_gate.py` → `tests/agent/test_tools_gate.py` | Renamed; retained tool validation, risk classification, and result presentation behavior. |
| `tests/agent/test_stage4_aux_model_gate.py` → `tests/agent/test_aux_model_gate.py` | Renamed; removed `test_auxiliary_import_gate` (source-tree import inspection, not runtime behavior). Provider fake was completed with production credential/cache hooks. |
| `tests/agent/test_stage4_terminal_fields.py` → `tests/agent/test_terminal_fields.py` | Renamed; retained canonical terminal-field behavior. |
| `tests/agent/test_stage8_prompt_paths.py` → `tests/agent/test_prompt_paths.py` | Renamed; retained prompt-path behavior. |
| `tests/agent/test_stage8_skill_continuations.py` → `tests/agent/test_skill_continuations.py` | Renamed; retained queued-skill continuation behavior. |
| `tests/agent/test_stream.py` | Retained and repaired scripted stream fixtures to use length completion and explicit finish calls; no test removed. |
| `tests/agent/test_interactive_iteration.py` | Retained and repaired stale interactive-loop scripts and assertions; focused checks covered all 16 cases (8 + 8 passed). |
| `tests/agent/subagents/test_auxiliary_ui_checkpoint08.py` → `tests/agent/subagents/test_auxiliary_ui.py` | Renamed; retained CLI/Telegram projection, usage accounting, and buffer behavior; removed unused `Path` import. |
| `tests/agent/subagents/test_checkpoint03.py` → `tests/agent/subagents/test_subagent_runtime_changes_and_delivery.py` | Renamed; retained change reporting, dependencies, and result delivery; removed unused `Path` import. |
| `tests/agent/subagents/test_checkpoint16_agent_limit.py` → `tests/agent/subagents/test_agent_limits.py` | Renamed; retained active-subagent limits. |
| `tests/agent/subagents/test_cleanup_checkpoint14.py` → `tests/agent/subagents/test_subagent_cleanup.py` | Renamed; retained cancellation cleanup/recovery; replaced an import of an old test helper with a local minimal helper; no test case removed. |
| `tests/agent/subagents/test_custom_roles_checkpoint10.py` → `tests/agent/subagents/test_custom_roles.py` | Renamed; retained role/preset/schema behavior. |
| `tests/agent/subagents/test_final_contracts.py` → `tests/agent/subagents/test_subagent_final_answer_contracts.py` | Renamed; retained answer-contract behavior. |
| `tests/agent/subagents/test_handoff_checkpoint06.py` → `tests/agent/subagents/test_handoff.py` | Renamed; removed one redundant task-spec construction assertion; retained `start_from` schema and handoff coverage. |
| `tests/agent/subagents/test_merge_checkpoint05.py` → `tests/agent/subagents/test_merge.py` | Renamed; retained Git merge/publication behavior. |
| `tests/agent/subagents/test_orchestrator.py` → `tests/agent/subagents/test_subagent_orchestration.py` | Renamed; retained orchestration, persistence, cancellation, and phased handoff behavior. |
| `tests/agent/subagents/test_preset_stability_checkpoint11.py` → `tests/agent/subagents/test_preset_stability.py` | Renamed; retained preset stability behavior. |
| `tests/agent/subagents/test_skill_checkpoint09.py` → `tests/agent/subagents/test_subagent_skill.py` | Renamed; removed unsupported negative/template-text assertions; retained runtime skill loading and delegation-gate behavior. |
| `tests/agent/subagents/test_swarm_schema_checkpoint12.py` → `tests/agent/subagents/test_swarm_schema.py` | Renamed; retained request validation behavior. |
| `tests/agent/subagents/test_integration_review_checkpoint07.py` → `tests/agent/subagents/test_integration_review_publication_gate.py` | Renamed; retained publication-gate coverage. |
| `tests/agent/subagents/test_isolate_checkpoint04.py` → `tests/agent/subagents/test_isolated_worktree_dependency_and_merge.py` | Renamed; retained Git-backed isolation and merge coverage (20 tests reported). One test was renamed to `test_committed_partial_implementation_is_inherited_for_verification`; an unused `subprocess` import was removed. |
| `tests/agent/subagents/test_injected_boundaries.py`, `tests/agent/subagents/test_phase_contracts.py` | Retained injected-port/failure-boundary and phase-contract behavior. |
| `tests/agent/subagents/test_validation_and_git_policy.py`, `tests/agent/subagents/test_role_settings.py` | Retained runtime policy/role behavior; these consume shared helpers from retained behavior modules. |
| `tests/agent/subagents/test_auxiliary_ui.py` | Repaired its settings fixture and helper imports to current module paths; the earlier reported collection failure was a stale renamed-helper import, subsequently repaired. |
| `tests/agent/test_subagent_api.py` | Removed helper `_patch_api_session`, its `get_model_access` import, and call sites: the helper only asserted `callable(get_model_access)`. No behavior assertions were reported removed; 27 API/control tests passed with `tests/agent/test_subagent_control.py`. |
| `tests/agent/subagents/test_subagent_control.py` | Retained cancellation behavior. |

### API, application, and other tests

| Module outcome | Result |
|---|---|
| `tests/apis/test_stage3_execution_records.py` → `tests/apis/test_execution_record_call_pairing_and_history.py` | Renamed; removed the test checking hard-coded cache-cost defaults and mutable internals; retained call/result pairing and history coverage. |
| `tests/apis/test_stage4_capabilities.py` → `tests/apis/test_model_prompt_cache_capability_policy.py` | Renamed; retained capability and autoprune behavior; same cache-factor snapshot test removal noted above (not counted twice). |
| `tests/apis/test_stage10_5_provider_gateway.py` → `tests/apis/test_provider_gateway_transport_contract.py` | Renamed; removed one library-only strict-schema helper test; retained gateway and cancellation behavior. |
| `tests/apis/test_stage10_5_registry_ownership.py` → `tests/apis/test_provider_registry_instance_ownership.py` | Renamed; retained registry ownership behavior; classified as architecture. |
| `tests/apis/test_checkpoint84_lsp_process.py` | Removed empty duplicate, not an original module; the two behavioral tests remain in `tests/apis/test_lsp_process_diagnostics.py`, which retains its slow classification. |
| `tests/apis/test_stage10_5_discovery_injection.py` | Removed empty duplicate, not an original module; the three retained injection/isolation tests are in `tests/apis/test_model_discovery_injection_isolation.py`. |
| `tests/apis/test_stage10_5_provider_capabilities.py` | Removed empty duplicate, not an original module; the parametrized three-case capability test remains in `tests/apis/test_plugin_owned_provider_capabilities.py`. |
| `tests/apis/test_stage10_5_admin_injection.py` → `tests/apis/test_provider_admin_injected_collaborator_isolation.py` | Renamed; fixed the constructor test to verify actual injected collaborators, removed unused `FakePlugin` and `Any`; five tests reported. |
| `tests/apis/test_stage10_5_checkpoint57_chatgpt_ownership.py` → `tests/apis/test_chatgpt_canonical_module_ownership.py` | Renamed; retained four runtime ownership tests. |
| `tests/apis/test_chatgpt_provider_payload_and_runtime.py` | Renamed from a historical checkpoint-named path; removed one import-identity test, retained payload/discovery/usage/continuation behavior. |
| `tests/apis/test_provider_management_runtime.py` | Renamed from a historical checkpoint-named path; retained provider-management and persistence behavior. |
| `tests/apis/test_empty_sse_stream_recovery.py`, `tests/apis/test_confirmed_tool_stream_interruption.py` | Renamed from historical checkpoint/API paths; retained SSE recovery and confirmed-tool interruption behavior. |
| `tests/apis/test_router_provider.py`, `tests/apis/test_lsp_client.py`, `tests/apis/test_registry.py` | Retained; removed the redundant router alias, LSP alias, and duplicate/default registry assertions as reported. |
| `tests/apis/test_context_pruner.py` | Retained runtime compaction coverage; removed two private `_share_threshold` constant-only tests: `test_prune_share_threshold_grows_with_context` and `test_prune_share_threshold_none_below_minimum`. |
| `tests/agent/test_subagent_api.py`, `tests/agent/test_subagent_control.py` | Retained injected API and cancellation behavior; 27 tests passed. |
| `tests/application/test_stage10_5_frontend_services.py` → `tests/application/test_frontend_services.py` | Renamed; retained frontend service behavior. |
| `tests/application/test_stage10_5_no_session_locator.py` → `tests/application/test_conversation_session_isolation.py` | Renamed; removed source-AST inventory checks; retained explicit-session state-isolation behavior. |
| `tests/application/test_stage10_5_owned_inversion.py` → `tests/application/test_owned_inversion.py` | Renamed; removed a redundant `ContextVar` source-text assertion; retained AST import-boundary and run-local skill-state behavior. Architecture marker updated. |
| `tests/application/test_stage9_frontend_services.py` → `tests/application/test_frontend_services.py` | Renamed; retained frontend services behavior. |
| `tests/application/test_stage8_skills.py` → `tests/application/test_skills.py` | Renamed; retained skill service behavior. |
| `tests/application/test_stage10_bootstrap.py` → `tests/application/test_application_bootstrap.py` | Renamed; removed one unused `completed` event from test setup. |
| `tests/application/test_stage10_diagnostics.py` → `tests/application/test_diagnostics.py` | Renamed; retained diagnostics behavior. |
| `tests/application/test_stage10_5_closure_fixes.py` → `tests/application/test_application_edge_contracts.py` | Renamed; retained file-change, prompt, and sanitizer contracts. Sanitizer import-order test remains individually slow. |
| `tests/application/test_model_transport.py` | Retained; added provider-double credential/cache hooks required by production transport. |
| `tests/application/test_memory_repository_factory.py` | Renamed from `tests/application/test_stage8_legacy_cleanup.py`; retained useful factory behavior and removed stale factory ownership, prompt-scan, preset-factory and canonical-source identity checks. |
| `tests/application/test_memory_repository_workflow.py` | Renamed from `tests/application/test_stage8_memory.py`; retained memory behavior and replaced tautological type assertion with written-versus-read contract check. |
| `tests/application/test_prompt_context_workflow.py` | Renamed from `tests/application/test_stage8_prompts.py`; retained prompt/preset behavior and removed unused root-path snapshots. |
| `tests/application/test_stage10_5_frontend_services.py` (the earlier rename) and `tests/application/test_stage10_5_no_session_locator.py` | Old paths are absent according to the rename report; destinations above are current. |
| `tests/application/test_frontend_maintenance.py` | Renamed from the frontend maintenance module reported in the earlier results; retained maintenance behavior. The exact former filename is not consistently evidenced. |
| `tests/application/test_frontend_session_boundaries.py` → `tests/application/test_frontend_session_workflows.py` | Renamed; retained session workflow and permissions behavior. |
| `tests/application/test_conversation_history.py`, `tests/application/test_memory_explicit_dependencies.py`, `tests/application/test_model_helpers.py`, `tests/application/test_model_invocation.py` | Audited and retained; reports found behavior-based coverage and no evidenced cleanup. |
| `tests/application/test_maintenance_scheduler_lifecycle.py` | Renamed from `tests/application/test_stage10_lifecycle.py`; covers `MaintenanceScheduler` shutdown and failure behavior. |
| `tests/application/test_dependency_boundaries.py` | Renamed from `tests/application/test_stage5_boundaries.py`; covers provider and application import boundaries. |
| `tests/application/test_preset_repository_workflow.py` | Renamed from `tests/application/test_stage8_presets.py`; covers preset service/repository behavior. |
| `tests/application/agent/test_finish.py` | Removed 11 lines of prompt-wording assertions; retained runtime tool-schema, correction, completion, and history checks. |
| `tests/application/agent/test_engine.py`, `tests/apis/test_tool_schemas.py`, `tests/application/test_conversation_history.py`, `tests/application/test_memory_explicit_dependencies.py`, `tests/application/test_model_helpers.py`, `tests/application/test_model_invocation.py` | Retained behavior-focused coverage; no rename/removal reported. |
| `tests/architecture/ownership.py` | Added the CLI `frame_cache` module to `INTERFACE_CLI`; no permission expansion. |

## Earlier waves

The two supplied results directories each contain 20 implementation reports, five review reports, and one integration report. The detailed reports document module-specific decisions; below are the mappings and explicit removals surfaced by the available integration and implementation evidence. Repeated test/module entries above are not additional test removals.

### `.data/subagents/20261025-013140-3169b7/results`

- Agent module renames reported by integration review: `test_architecture.py` → `test_agent_architecture.py`; `test_checkpoint87_proxy_retry.py` → `test_agent_response_continuation.py`; `test_stage10_5_checkpoint26_main_tool_round.py` → `test_main_tool_round.py`; `test_stage10_5_checkpoint26_stream_result_order.py` → `test_stream_result_order.py`; `test_stage10_5_injection.py` → `test_agent_run_injection_and_lifecycle.py`; `test_stage10_run_telemetry.py` → `test_run_telemetry.py`; `test_stage10_telemetry.py` → `test_telemetry.py`; `test_stage3_tools_gate.py` → `test_tools_gate.py`; `test_stage4_aux_model_gate.py` → `test_aux_model_gate.py`; `test_stage4_terminal_fields.py` → `test_terminal_fields.py`; `test_stage8_prompt_paths.py` → `test_prompt_paths.py`; `test_stage8_skill_continuations.py` → `test_skill_continuations.py`.
- Subagent module renames reported: `test_auxiliary_ui_checkpoint08.py` → `test_auxiliary_ui.py`; `test_checkpoint03.py` → `test_subagent_runtime_changes_and_delivery.py`; `test_checkpoint16_agent_limit.py` → `test_agent_limits.py`; `test_cleanup_checkpoint14.py` → `test_subagent_cleanup.py`; `test_custom_roles_checkpoint10.py` → `test_custom_roles.py`; `test_final_contracts.py` → `test_subagent_final_answer_contracts.py`; `test_handoff_checkpoint06.py` → `test_handoff.py`; `test_merge_checkpoint05.py` → `test_merge.py`; `test_orchestrator.py` → `test_subagent_orchestration.py`; `test_preset_stability_checkpoint11.py` → `test_preset_stability.py`; `test_skill_checkpoint09.py` → `test_subagent_skill.py`; `test_swarm_schema_checkpoint12.py` → `test_swarm_schema.py`; `test_integration_review_checkpoint07.py` → `test_integration_review_publication_gate.py`; `test_isolate_checkpoint04.py` → `test_isolated_worktree_dependency_and_merge.py`.
- Explicit removals reported: `test_auxiliary_import_gate` (source inspection); one redundant task-spec assertion (no test name/count given); unsupported negative/template assertions from the skill module (no names/count given); one redundant task-spec construction assertion (reported separately in another worker result, so exact aggregate count is unresolved); unused `FRONTEND_LIBRARIES` constant (not a test); an unused `Path` import (not a test); no assertions removed from several other audited modules. Reports conflict on whether the handoff assertion is described as one redundant assertion or one test; do not aggregate these descriptions into an exact test count.
- The integration report records 24 renamed, 16 retained and 0 deleted *original modules* in its audited scope. It also records an unresolved test run: 660 passed, 7 failed in a combined agent/API run; those failures are described in the original integration report, not silently counted as passing here.

### `.data/subagents/20261025-014344-2dea1e/results`

- Reported API mappings: `test_stage3_execution_records.py` → `test_execution_record_call_pairing_and_history.py`; `test_stage4_capabilities.py` → `test_model_prompt_cache_capability_policy.py`; `test_stage10_5_provider_gateway.py` → `test_provider_gateway_transport_contract.py`; `test_stage10_5_registry_ownership.py` → `test_provider_registry_instance_ownership.py`; `test_checkpoint84_lsp_process.py` → `test_lsp_process_diagnostics.py`; `test_stage10_5_discovery_injection.py` → `test_model_discovery_injection_isolation.py`; `test_stage10_5_provider_capabilities.py` → `test_plugin_owned_provider_capabilities.py`; `test_stage10_5_admin_injection.py` → `test_provider_admin_injected_collaborator_isolation.py`; `test_stage10_5_checkpoint57_chatgpt_ownership.py` → `test_chatgpt_canonical_module_ownership.py`. Several results additionally name behavior-renamed modules: `test_empty_sse_stream_recovery.py`, `test_confirmed_tool_stream_interruption.py`, `test_chatgpt_provider_payload_and_runtime.py`, and `test_provider_management_runtime.py`; the source filenames for each of those are not consistently recorded in the available outcomes.
- Explicitly named removals: `test_prune_share_threshold_grows_with_context`, `test_prune_share_threshold_none_below_minimum`; one cache-cost default/mutable-internals test (name not reported); one library-only strict-schema helper test (name not reported); one ChatGPT import-identity test (name not reported); one duplicate ephemeral-registration/cache-invalidation test plus one default-timeout snapshot assertion (names not reported); one standalone API strict-schema test in the gateway report (may refer to the same strict-schema test above; overlap is unresolved); `_patch_api_session` helper and `callable(get_model_access)` assertion (not a behavior test); unused router/LSP aliases (not tests). Do not sum overlapping descriptions as exact distinct test counts.
- The reports note that an empty duplicate `tests/apis/test_checkpoint84_lsp_process.py` was removed after its behavioral test had already been renamed. This was a zero-line duplicate, not a second original module or test. The API integration outcome reports 28 API modules after cleanup and the old duplicate path absent.
- Test outcomes include a broader `tests/agent tests/apis` run with 660 passed and 7 failed, alongside focused successful groups. The seven failures are not presented as passing, and the available evidence does not establish one definitive aggregate number of deleted tests for this wave.

## Final reference repair outcomes

- Checked reported move mappings against the tree. Six empty old-path files remain despite reports of removal: `tests/architecture/test_stage10_5_checkpoint54_contracts.py`, `tests/architecture/test_stage10_5_frontend_contracts.py`, `tests/commands/test_checkpoint35_autoprune.py`, `tests/agent/subagents/test_preset_stability_checkpoint11.py`, `tests/agent/subagents/test_skill_checkpoint09.py`, and `tests/agent/subagents/test_swarm_schema_checkpoint12.py`. Each is zero bytes; replacements exist for the latter three, but no recovery or deletion was performed. Other old paths represented by the 41 checked move records were absent. The exact duplicate-basename check found no multiple current files with one basename; two historical frontend-service sources were reported mapped to the same destination `tests/application/test_frontend_services.py`, and the original source contents are not recoverable from the available reports.
- Fixed stale classification paths in `tests/markers.py`: the application boundary and factory coverage now have their recorded destination paths; removed slow node IDs that no longer name tests.
- Exact outcomes from the supplied completed workers: subagent-waiting test repair, focused test 2 passed and module 6 passed; six application renames, focused group 39 passed; tool identity/closure/runtime tests 28 passed and 9 deselected, and two focused closure checks 2 passed; event tests 15 passed; architecture frontend/run-tools checks 7 passed; provider/frontend-neutral checks 5 and 2 passed; stage10 contract checks 15 passed; agent/provider architecture checks 1 and unit check 1 passed; application/bootstrap architecture checks 7 passed; CLI/configuration architecture checks 3 passed; core/documents checks 5 passed; infrastructure/package checks 6 passed; provider/session/insights checks 4 passed; localization/Telegram plus related checks 35 passed and 2 deselected; tool-registry contract tests 3 passed; compression tests 7 passed; notification/autoprune tests 9 passed; model/diagnostics tests 7 passed (expanded model group 14 passed); diagnostics-routing tests 7 passed. Counts are per exact commands in the worker reports and are not aggregate unique-test totals.
- Subagent API report path corrections: the active modules are `tests/agent/test_subagent_api.py` and `tests/agent/test_subagent_control.py`; neither `tests/agent/subagents/test_subagent_api.py` nor `tests/apis/test_subagent_api.py` exists. `tests/application/agent/test_finish.py` imports the actual API test helper from `tests.agent.test_subagent_api`.
- Unresolved recovery/evidence issues: multiple worker reports describe earlier broad runs with failures (including 660 passed/7 failed in an earlier wave); this batch did not rerun tests, and those failures remain unresolved in the supplied evidence. Six empty historical paths above remain because available reports do not provide recoverable contents, so no reconstruction was attempted. The two historical frontend-service sources mapping to one destination are likewise unresolved. Previously reported aggregate deletion totals remain indeterminate because duplicate and overlapping removal descriptions cannot be reconciled. Documentation requirements were reviewed: DOCS.md requests updating `/help` when public behavior changes; this task changed only test-path documentation/references, so no help content was changed.

## Duplicate and evidence notes

- The implementation reports explicitly describe empty duplicates removed in this batch: `tests/apis/test_checkpoint84_lsp_process.py`, `tests/apis/test_stage10_5_discovery_injection.py`, and `tests/apis/test_stage10_5_provider_capabilities.py` were each described as zero-line/empty duplicates in findings from separate workers. Their behavior-bearing replacements remain `test_lsp_process_diagnostics.py`, `test_model_discovery_injection_isolation.py`, and `test_plugin_owned_provider_capabilities.py`, respectively. The discovery and capability worker reports independently described the old file as deleted/empty; verify the filesystem if the environment does not reflect those completion reports.
- A second earlier report also describes the LSP old path as an empty duplicate. This overlaps the same path and is not a separate duplicate count.
- Aggregate unique removed-test count across all waves is unresolved: some reports count assertions, some tests, and some helper/source checks, while multiple reports may describe the same strict-schema or handoff assertion. Names/counts above are kept at their individual evidence level rather than inferred.
- Current search found no Python-test import consumers of the renamed old modules surfaced by the reports. The marker path for the owned-inversion rename now points at `application/test_owned_inversion.py`; LSP diagnostics remains slow, provider-registry ownership remains architecture, and the application edge-contract sanitizer test remains individually slow. Existing stage/checkpoint names still in `tests/markers.py` belong to modules that remain under those paths, not stale rename consumers.
- Documentation review: `AGENTS.md` requests review of `/help`; no `/help` file/content is present in the supplied project documentation read, so no help edit was made. No source files were changed for this documentation/reference-repair task.
