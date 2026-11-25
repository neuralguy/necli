# Disk-backed session archives

## Storage decision

`history.json` remains the canonical manifest inside each session directory. Compressed message payloads and completed task details move to immutable, content-addressed files in `payloads/`. The manifest retains message identity, order, accounting and compression boundaries, plus references to those payloads. There is no second authoritative archive or new derived archive index

The repository synchronizes payload files before atomically publishing and synchronizing the manifest. The application replaces live owners only after the complete save and journal compaction succeed. Interrupted publication may leave unreferenced immutable files, which are not deleted automatically. Existing inline histories remain readable and migrate on a successful save. Branches copy referenced files into their own directories before publication

Archive references do not cache loaded content. Session snapshots copy references and compact metadata, not historical payloads. Completed inspection runs release calls, output, results and controls. Session activity, CLI buffers, Telegram details and terminal replay have disk-backed owners. Task navigation retains only the selected worker and releases its data and formatted lines on navigation or close. Explicit exports, task inspection, search and file reads can temporarily materialize the requested data

Continuity notes use the latest summary and active messages rather than rescanning compressed payloads. Full and tail replay are reconstructed from canonical session data. Search retains its existing rebuildable SQLite index. Tool-result IDs remain in compact message metadata so a crash between archive publication and journal cleanup cannot recover the same command twice

## Measurement method

Measurements compare the clean `f9b4fe52` baseline with the implementation, in separate Python processes using the same local environment on Linux and Python 3.10. Temporary synthetic session directories were used. No user archive was modified. The workflow calls the real `FrontendSessionService.compress`, `SessionService.save` and `SessionService.load` operations with a deterministic supplied summary and token counter. It does not measure a remote model request or manually truncate lists

Live allocation figures come from `tracemalloc` started after imports and composition. They include Python objects allocated during the scenario, not all process memory. RSS and process high-water RSS come from `/proc/self/status` in KiB. `resource.ru_maxrss` was rejected for the final comparison because the launcher inherited an unrelated larger high-water value. No explicit garbage collection or allocator trimming was used

Time measurements are single-run wall-clock observations under concurrent local test activity, not throughput guarantees. New compression includes durable writes of previously resident immutable payloads, so it is expected to perform more filesystem work than merely recording a boundary

### Message scenario

Each of three cycles appends sixteen user/assistant/tool-result groups. Every tool-result message has a 262144-character content string and an independent 262144-character structured output string. Each cycle compresses the complete active history, saves it again and reopens it. The final archive contains 144 messages

| Metric | Baseline | Disk-backed |
| --- | ---: | ---: |
| Live allocations after cycle 1 compression | 8547146 B | 189017 B |
| Live allocations after cycle 2 compression | 17016586 B | 298145 B |
| Live allocations after cycle 3 compression | 25485513 B | 390468 B |
| Live allocations with reopened cycle 3 session also present | 50788083 B | 512078 B |
| Peak traced allocations | 101617651 B | 10917279 B |
| RSS after cycle 3 compression | 76820 KiB | 36952 KiB |
| Peak RSS | 126276 KiB | 38888 KiB |
| Cycle 3 compression time | 1.133 s | 2.224 s |
| Cycle 3 ordinary save time | 0.906 s | 0.290 s |
| Cycle 3 reopen time, including consolidation save | 1.050 s | 0.365 s |

The last compression released roughly 98.5% of retained traced allocations relative to the baseline. RSS decreased by a different amount because imports, Python arenas and filesystem/runtime allocations are outside the retained archive payload count. Functional tests additionally replace archive reads with a failure while saving, reopening and compressing again, proving that those paths do not silently reload the old archive

### Completed-worker and viewer scenario

Three cycles each start three workers and produce twelve tool calls per worker. Every tool output has 65536 characters and every final answer has 131072 characters. Events pass through the real `SubagentActivity`, `TypedEventRecorder`, `CliAgentProjection` and persistence owners. Each cycle then compresses and saves, opens a task overlay, switches worker and closes it. The overlay formatter uses prompt and response rows to isolate archive loading from expensive terminal layout

| Metric after cycle 3 | Baseline | Disk-backed |
| --- | ---: | ---: |
| Live allocations after compression | 10945736 B | 1040308 B |
| Live allocations with selected log open | 10985835 B | 1195081 B |
| Live allocations after closing the log | 10985955 B | 1041183 B |
| Peak traced allocations | 56529361 B | 13853203 B |
| RSS after compression | 83216 KiB | 52284 KiB |
| Peak RSS | 107268 KiB | 61528 KiB |
| Finish event and persistence time | 0.311 s | 0.902 s |

Direct resident-string ownership was inspected without invoking lazy properties. The following counts are characters reachable within each specified owner, not unique allocated bytes. Baseline values overlap because several owners share strings

| Owner after cycle 3 | Baseline characters | Disk-backed characters |
| --- | ---: | ---: |
| Task inspection registry | 9441945 | 54 |
| Session subagent activity | 7081533 | 45 |
| Session archived CLI runs | 1880502 | 141 |
| CLI completed trackers | 2423517 | 0 |
| Replay payloads | 7082352 | 0 |

The remaining characters are compact model/run/navigation metadata, not log payloads. Live allocations after each disk-backed cycle were 833537 B, 963655 B and 1040308 B. The small increase includes compact references and runtime bookkeeping. Closing the selected log released roughly 154 KiB of traced allocations in the final cycle, without a corresponding immediate RSS reduction

## Functional coverage

The acceptance checks cover full, partial and repeated compression, reopening and continuation, unchanged accounting, pending native tool batches, independent branch edits and deletion of the source session, selected-worker navigation and closing, full and tail replay, complete task results, full Markdown export, archive search and expanded `history.json` reads

Persistence fault injection covers payload writes, manifest publication, summary writes and journal compaction. Recovery is also checked after a durable compressed archive is published but journal cleanup fails. A real CLI process is killed while executing its next command, then restored without repeating the completed command

The explicit related unit, integration, composition, storage, architecture, export, search, isolation and memory-owner selection passed 345 tests. Tests are run with `-m 'not live'` because the repository default selects only unit tests. An additional 162-test focused run passed after final import cleanup. The final file-reader and archive checks passed 61 tests. Real-process crash recovery, restored history after background detachment, new-chat isolation and branch detachment also passed

Two legacy PTY scenarios timed out under concurrent workload. The new-chat scenario also timed out on the clean baseline while waiting for terminal output. Both the new-chat and branch scenarios subsequently passed individually without production-code changes. Their initial timing failures are retained here rather than hidden as passing concurrent runs

Existing test fixtures for compression interruption, search result-cache injection and clipboard keyword arguments were incompatible with the baseline runtime. Their failures were reproduced at `f9b4fe52`, then the fixtures were updated without weakening observable assertions. A legacy archive missing `compressed_stats.total_cost` also failed on the baseline and now loads without losing its recorded token totals

## Changed areas

- `core/models/archive.py`, `core/models/session.py`, `core/models/agent_events.py` and `core/ports/session.py` define immutable archive references, lazy message payloads and the durable-history event
- `application/sessions/service.py`, `session.py`, `event_recorder.py`, `application/frontend/session_service.py`, `application/agent/runner.py` and `application/agent/subagents/activity.py` coordinate snapshots, publication, completed-task eviction and owner binding
- `infrastructure/persistence/session_payloads.py`, `sessions.py`, `session_journal.py`, `infrastructure/session/notes.py`, `infrastructure/tools/files/read.py` and `infrastructure/tools/tasks.py` implement immutable storage, recovery, selected reads and complete inspection
- `interfaces/cli/ui/agent/render_store.py`, `replay.py`, `presenter.py`, `projection.py`, `subagent_read_model.py`, `subagent_view.py` and `subagent_overlays.py` release presentation copies while preserving replay and selected log views
- `interfaces/telegram/projection.py` and `bootstrap/telegram_frontend.py` unload completed Telegram worker details through the application boundary
- Related tests, `README.md`, `DOCS.md` and the English/Russian `/help` translations document and verify the behavior. The existing `AGENTS.md` architecture and persistence instructions remain applicable without changes
