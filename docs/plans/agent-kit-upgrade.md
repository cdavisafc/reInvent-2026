# Upgrade from `temporal-agent-harness` 0.11.0 to `temporal-agent-kit` 0.16.0

Every agent project here depends on `temporal-agent-harness` 0.11.0 from PyPI. Upstream renamed
the package to `temporal-agent-kit` in 0.12.0 and has released up to 0.16.0 (2026-12-13). The
upgrade removes two of our workarounds:

| Workaround | Removed by |
|---|---|
| `openai==3.8.0` pin (+ `tests/test_openai_pin.py`): 0.11 reads `event.name` eagerly on every streamed tool call | [#337](https://github.com/temporal-community/temporal-agent-kit/pull/337), in 0.14.0 |
| Running the UI from the source copied into `temporal-agent-kit/`, because 0.11's UI won't start a session with no Worker polling | [#316](https://github.com/temporal-community/temporal-agent-kit/pull/316), in 0.13.0 (not 0.12.x) |

## What changes between 0.11 and 0.16 that affects us

From the release notes, [0.12.0](https://github.com/temporal-community/temporal-agent-kit/releases/tag/0.12.0)
to [0.16.0](https://github.com/temporal-community/temporal-agent-kit/releases/tag/0.16.0):

- **Rename (0.12.0).** Package `temporal-agent-harness` → `temporal-agent-kit` (extras keep their
  names), CLI `temporal-agent-harness` → `temporal-agent-kit`, and modules:
  - `temporal_agent_harness.harness.<module>` → `temporal_agent_kit.<module>`;
    `temporal_agent_harness.<module>` → `temporal_agent_kit.<module>`;
  - `ai_sdks.openai_agents_harness` merges into `ai_sdks.openai_agents`;
  - `AgentHarnessPlugin` → `AgentKitPlugin`, `harness_observer_factory` → `kit_observer_factory`.

  No workflow, signal, update, query, activity or task-queue name changed.
- **No more `session-manager` (0.13.0).** `serve` starts sessions itself. The agent registry is
  now a workflow the server runs, and it **persists across restarts**: `serve agents.toml`
  registers the file's agents at startup, and starting with fewer files no longer removes
  agents (use `temporal-agent-kit agents retire|delete`). This replaces the "sticky registry"
  behaviour we work around today.
- **Event schema change (0.15.0, breaking).** Model events now require `model_interaction_id`.
  Sessions recorded before 0.15.0 can't be read by 0.15+. A 0.11 server reading events from a
  0.16 Worker is also untested, so **server and Workers must be upgraded together.**
- **`temporalio>=1.35.0`** is still required, as in 0.11. Our `temporalio` override (the
  activity-sessions prerelease wheel, 1.34.0+sessions) stays as it is.
- **Optional (0.16.0):** `stream_model_deltas_default=False` on `AgentWorkflowRunner` stops
  streaming text deltas as Signals, which are most of a long session's history growth. Worth
  considering for replay cost (research doc, items 6 and 8), but not part of this upgrade.

## Steps

### 1. `react_agent_sessions` only (test on AgentCore)

- `pyproject.toml`: `temporal-agent-harness[...]>=0.11.0` → `temporal-agent-kit[...]>=0.16.0`
  in both places. Remove the `openai==3.8.0` pin, and delete `tests/test_openai_pin.py`.
- Imports in `agentcore_worker.py`, `workflow.py`, `human_tools.py`, `tool_activities.py`,
  `tests/test_agent_schema.py`; regenerate `ReactAgent.schema.json` if it changed.
- README: CLI name, drop `session-manager` from the run table, use the built-in UI on :8000,
  delete "Running the UI from the agent kit (temporary)".
- Test locally (`uv run pytest`), then deploy and test on AgentCore: a turn with a tool call
  ("What's the weather in Tokyo?") and `ask_user`.

**Found on the first AgentCore run (2026-12-13): pin `openai<3.67`.** `openai` 3.67.0
(2026-12-11) added `ResponseMediaUserMessageParam` to the input-item union. On AgentCore, the
model activity decoded the plain-text user message as that type, so its content became an
iterator over the string's characters, and every model call failed with
`7 validation errors for ValidatorIterator`. It doesn't reproduce locally with the same
`openai`, `openai-agents`, `pydantic` and Python versions; the cause of the difference is
unknown. `tests/test_openai_message_roundtrip.py` guards the pin. Apply the same pin to the
other projects in step 2.

**Build ID:** the Worker's code changes under build ID `1.0.0`. Pinned sessions started on the
old code may fail to replay on the new Worker. For the test: start new sessions only, and
terminate the old ones (0.16 can't read them anyway). For a release, bump `TEMPORAL_BUILD_ID`
and register the new Worker Deployment Version.

**While step 1 is in progress, the combined demo is broken:** `order_support` runs the local
`serve` (0.11) over `react_agent_sessions/agents.toml`. Run `serve` from `react_agent_sessions`
(0.16) instead for the test.

### 2. The other projects

**Status (2026-12-13):** step 1 verified on AgentCore. `order_support` upgraded (with the
`openai<3.67` pin and its guard test), and the combined demo and the temporary-UI section moved
to the built-in UI on :8000. `react_agent` deliberately left on 0.11.0 for now, with a banner in
its README. (`strands_agent` never used the kit, and
has been removed: the sample lives in `temporalio/samples-python`.)

Once step 1 works on AgentCore, the same changes in `react_agent` and `order_support`,
plus the root `README.md` run table. `agent_status` doesn't depend on the kit:
it finds sessions with a visibility query (`TaskQueue` + `WorkflowType`), which is unaffected by
sessions no longer being children of a session-manager workflow.

### 3. Clean up

**Status (2026-12-13):** `temporal-agent-kit/` and its nested gitlink deleted, and the
`status_page.py` comment repointed at the upstream repo. The research doc items are done in
`agent-kit-serverless-gaps.md`.

- Delete `temporal-agent-kit/` from the repo, including the nested gitlink at
  `temporal-agent-kit/typescript/apps/ui/temporal-agent-kit`. Then repoint the style comment at
  `agent_status/status_page.py:193`, which names a file in that copy, at the upstream repo.
- Research doc: mark item 11 fixed (0.14.0), and item 10 (0.13.0) once checked. Update
  `docs/research/agent-kit-serverless-gaps.md` to match.
