# Test groups

Keep tests that execute an observable mechanism: verify returned results, produced files, state transitions, isolation, persisted data, or CLI/tool output. Do not add source-text substring scans, import-only smoke checks, tautological mocks, or tests of deleted features. Prefer focused tests for affected subsystems over repeatedly executing every long-running scenario

Markers are assigned during collection. Each test belongs to exactly one category: `unit`, `architecture`, `integration`, or `live`. The additional `slow` marker identifies expensive scenarios independently of category.

| Marker | What it covers | When to run |
| --- | --- | --- |
| `unit` | Individual functions and classes, usually with mocks | After ordinary changes |
| `architecture` | Executed ownership, composition, and runtime boundary behavior | After refactoring |
| `integration` | Components working together | After logic changes |
| `slow` | Subprocesses, PTY, and expensive end-to-end scenarios | Before a commit or release |
| `live` | Real external APIs | Manually only |

From the project root, after installing development dependencies:

```bash
pytest -q                              # fast unit tests by default
pytest -q -m 'unit and not slow'       # fast unit tests
pytest -q -m 'architecture and not slow'
pytest -q -m 'integration and not slow'
pytest -q -m 'slow and not live'       # all expensive tests
pytest -q -m 'not live'                # all local tests, including slow tests
NECLI_LIVE_TESTS=1 NECLI_API_KEY=... pytest -q -m live
```

A command-line `-m` expression **replaces** the default expression from `pytest.ini`. Explicitly exclude `live` when combining groups.

`pytest -q -m live` skips real API tests unless `NECLI_LIVE_TESTS=1` is set. Tests that use tools also require `NECLI_LIVE_TOOL_TESTS=1` and an isolated environment: they give the model access to files and commands and may incur charges.

New tests should go in the corresponding directory (`tests/architecture`, `tests/integration`, or `tests/live`) or use an explicit module marker such as `pytestmark = pytest.mark.integration`. Tests elsewhere default to `unit`. Use `@pytest.mark.slow` on individual expensive tests; legacy exceptions are centralized in `tests/markers.py`. When renaming a test module, update its path there whenever it has an explicit semantic or slow classification. Test modules are organized by subsystem and behavior; `DOCS.md` section 1.8 summarizes the current areas. The evidence-based rename and test-cleanup ledger is in [AUDIT.md](AUDIT.md). Do not rename marker categories without updating developer and CI commands.
