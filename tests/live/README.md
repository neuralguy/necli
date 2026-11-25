# Optional real-provider integration tests

These tests are not part of normal CI and may incur API costs.

Use an isolated test key with limited permissions / billing, and a disposable
working environment. The key stays in `NECLI_API_KEY`: **do not pass it with
`--key`**, commit it, or put it in a shell command saved to history.

```bash
export NECLI_LIVE_TESTS=1
export NECLI_LIVE_BASE_URL=https://apihub.agnes-ai.com/v1
export NECLI_LIVE_MODEL=agnes-2.5-flash
# Supply NECLI_API_KEY securely as an environment variable outside the repository.
uv run --group test pytest -q tests/live/test_openai_compatible_live.py -k simple_answer
```

For the optional agent tool-call scenario, run in an isolated sandbox and set
`NECLI_LIVE_TOOL_TESTS=1` explicitly. It uses `--allow-all`, which permits tools
such as shell as well as file tools, and its process environment contains the
API key. Do not run that variant on a machine with sensitive files or secrets.

Network access, a valid test key and a model with tool calling are required.
A provider/model refusal or a rate limit is a live integration failure, not a
unit-test failure. Test sources and output ZIP contain no real credentials.
