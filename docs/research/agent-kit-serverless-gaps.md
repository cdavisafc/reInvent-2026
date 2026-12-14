# temporal-agent-kit on serverless Workers: the gaps we hit

This report documents every problem with temporal-agent-kit (shipped as `temporal-agent-harness` 
up to 0.11) that we ran into while running its agents as Temporal Serverless Workers on Amazon 
Bedrock AgentCore Runtime (minus a few that were addressed during that development process). 
Most were found on temporal-agent-harness 0.11.0 to 0.11.1; gaps 4 and 7 were found on
temporal-agent-kit 0.16.0. All those remaining on this list were checked against 0.16.0 on 
2026-12-13, and all are still present (5 is improved). 

## The theme

The gaps that matter most aren't bugs. The kit originally assumed a Worker that is always running, 
and remnants of that view remain. A serverless Worker breaks that assumption in three ways:
- **Holding an activity open is expensive.** A serverless Worker drains only once no activity is
  in flight. So an activity that waits holds a compute session, and its bill, for as long as it
  waits. This includes when an agent is waiting on a sub-agent to complete; if the sub agent is
  waiting on a user, its compute is freed, but the parent agent holds the compute.
- **Anything that needs a Worker wakes one.** Each query or update goes to a Worker. With no
  Worker running, the server invokes one, with a cold start and a replay. So a UI that polls keeps
  Workers alive, and a UI that waits on a query before letting you type makes you wait out a
  cold start.
- **No Worker is normal.** Between uses, a serverless agent has no Worker running. A UI that
  checks for a polling Worker labels such an agent as down (I believe the base Temporal UI also
  suffers from this.)

The fixes are design changes in the kit. Those designs were reasonable for a long-lived Worker.
The rest are ordinary bugs and rough edges, a few of which only show up on AgentCore.

## Summary

| # | Gap | Kind | Our workaround | Upstream |
|---|---|---|---|---|
| 1 | A subagent turn holds the parent's Worker while the child waits | Always-on assumption | `order_support/subagent_signals.py` | Issue drafted, not filed |
| 2 | The UI wakes the Worker while a session is open | Always-on assumption | Close the session's tab | Not raised |
| 3 | Status queries must outlast a cold start | Always-on assumption | None | Not raised |
| 4 | A new session's input stays disabled until a Worker cold-starts | Always-on assumption | None | Not raised |
| 5 | The UI reports a scaled-to-zero agent as having "No worker" | Always-on assumption | None | Not raised (blocking fixed in 0.13.0) |
| 6 | The developer can't choose what context a subagent gets | Design gap | `order_support/subagent_signals.py` sends the parent's conversation | Not raised |
| 7 | No home for policy across sessions: sessions are a derived view, with no manager | Design gap | None | Not raised |
| 8 | `serve` can't read payloads offloaded to S3 | Bug | `large_payload_offload=None` on the Workers | Not raised |
| 9 | `subagent_toolset` tools fail from an OpenAI Agents SDK parent | Bug | `order_support/keyword_tools.py` | Not raised |
| 10 | The Strands plugin doesn't pass `opentelemetry` through the sandbox | Bug (shows on AgentCore) | `hosted_agents.workflow_runner()` | Not raised |
| 11 | The UI timeline drops a reused subagent's actions on later turns | Bug (UI) | None | Not raised |
| 12 | The UI asks a person to approve a call that auto mode is still evaluating | Bug (UI) | A faster judge model shrinks the window | Not raised |
| 13 | A handler's failure reaches the UI as `str(e)` only | Rough edge | Log the traceback in the handler | Not raised |

"Not raised" means there's no issue on temporal-agent-kit yet. Filing one is public, so each
waits for a go-ahead.

## Assumes an always-on Worker

### 1. A subagent turn holds the parent's Worker while the child waits

The parent drives each subagent turn with the `run_subagent_turn` activity, which sends the
message and then waits, heartbeating, until the child's `turn_end`. When the child waits on a
person (a tool approval), the child's Worker drains but the parent's can't, for up to the
activity's 1-hour timeout. Still present in 0.16.0.

- **Workaround:** `SubagentSignalRunner` in `order_support/subagent_signals.py`. A short activity
  sends the message, the parent waits in its workflow, and the child signals the reply. It
  overrides private kit hooks, so it can break on a kit upgrade. Its tests pass on 0.16.0; not
  yet verified on AgentCore.
- **Upstream:** an issue proposing this change is drafted, not filed.

### 2. The UI wakes the Worker while a session is open

While a session is open in a visible tab, the UI polls its status with a workflow query every
30s, and reads its event stream, which the workflow answers. Each one needs a Worker, so an open
idle session keeps re-invoking or holding one. Browsers count a tab as visible when it's the front
tab of a hidden window (seen with Island). Still present in 0.16.0 (the UI's `idlePollMs` is
30000).

- **Workaround:** close the session's tab.
- **Fix idea:** don't poll idle sessions, or serve status without a Worker (search attributes,
  memo).

### 3. Status queries must outlast a cold start

The Temporal server gives a query about 30s to reach a Worker and get an answer. With an
always-on Worker, a query comes close to that only when the workflow's sticky Worker has gone
away: the query first waits on the dead sticky queue, then falls back to the normal queue, where
another Worker replays the history before answering. With a serverless Worker that is the normal
case, and the wait also includes the invoke and the cold start. If the total goes past 30s, the
query fails, even though it woke a Worker.

- **With session affinity** (server branch `schoeff/agentcore-session-wci-hooks`), it's a bit
  better. The query goes straight to the session's queue, so there's no wait on a dead sticky
  queue (up to 10s). The cold start and the replay remain.
- **Timing:** not yet measured.
- **Fix idea:** retry once. The first query has already woken the Worker.

### 4. A new session's input stays disabled until a Worker cold-starts

Seen 2026-12-13 on `react_agent_sessions` with `temporal-agent-kit` 0.16.0. After **New
session**, the chat input stays disabled for 3–5s before you can type the first message.

- **Cause:** the UI keeps a session "connecting", with the input disabled, until the first read
  of its event stream returns. That read is `GET /api/attach`, and `AgentClient.attach` starts
  with `get_status()` (`agent_client.py`), a workflow query, then reads the stream's offset. A
  new session has no Worker, so the query waits for the whole wake-up path: the invoke, the
  microVM, Python imports, secrets, `Client.connect`, the first workflow task (gap 3). The UI also queries `/api/agent-interface`,
  but doesn't wait for it.
- **Why it matters:** the first turn needs a Worker anyway, but the UI makes the person wait for
  it *before* typing. The cold start could overlap with typing instead of adding to it. For a
  session it just created, the UI already knows what the query returns: no events, offset 0, no
  turn running.
- **Suggested fix:** don't gate input on a query a Worker must answer. For a new session, enable
  the input at once and attach in the background. More generally, serve session status without
  a Worker (gaps 2 and 3).
- **Workaround:** none. Timing not yet broken down into its parts.

### 5. The UI reports a scaled-to-zero agent as having "No worker"

The UI decides whether an agent is up by whether a Worker has polled its task queue in the last
2 minutes (`web/task_queue_status.py`). For a serverless agent, no Worker is the normal state
between uses, yet the agent picker and idle sessions show a "No worker" chip, styled as a
fault. A user who doesn't know how serverless Workers behave reads that as something broken.

- **Improved in 0.13.0** ([#316](https://github.com/temporal-community/temporal-agent-kit/pull/316)):
  the new-session dialog used to disable such an agent outright. Now it only warns, with the
  hint "Unless this agent runs on serverless workers that start on demand, start one before you
  use the session", and the session starts fine. The label is what's left.
- **Workaround:** none.
- **Suggested fix:** treat a queue backed by a Worker Deployment with a current serverless
  version as ready, and show it as "starts on demand" rather than "No worker".

## Design gaps

### 6. The developer can't choose what context a subagent gets

What a subagent sees of its parent's conversation should be the agent developer's decision, and
it differs by use. Sometimes a subagent should see the conversation, because its decisions depend
on it. Sometimes the point of a subagent is to *limit* its context. Today the kit decides:
`subagent_toolset`'s `<key>_ask` passes the child only the parent model's message.

- **Example:** in the order-support demo, the customer asked the Concierge about order 1028
  (handled only by Shipping), then asked for a refund of order 1042. Orders only ever saw 1042,
  so its auto-mode judge took 1042 to be the order under discussion, and the refund escalated
  when it should have been rejected. Always passing the whole conversation would be just as
  wrong for a subagent meant to work from a narrow context.
- **Workaround:** `SubagentSignalRunner` in `order_support/subagent_signals.py` takes a
  `conversation=` callable. Before each message, the parent signals the child its conversation
  so far, and the specialists' judge reads it.
- **Suggested direction:** a programming model and configuration that let the developer decide,
  per subagent, what context it receives: nothing, a summary, or the full transcript.
- **Related:** the same holds for compute. On AgentCore each subagent workflow gets its own
  runtime session, which may not always be what the developer wants. That choice belongs to the
  Temporal–AgentCore integration rather than the kit.

### 7. No home for policy across sessions: sessions are a derived view, with no manager

Since 0.13 (checked against 0.16.0), nothing owns the set of sessions. 0.11's session manager
(sessions were its child workflows) is gone. A session is now whatever matches a visibility
query built from the registry, `(WorkflowType = … AND TaskQueue = …) AND ParentWorkflowId IS
NULL` (`web/sessions.py`), and `serve` starts each one directly as a top-level workflow.

- **What it gets right:** listing sessions needs no Worker (useful on serverless), and there's no
  parent whose termination ends every session, as in 0.11.
- **The gap:** policy that spans sessions has nowhere to live.
  - *Inside an agent workflow* (`AgentConfig`), a policy sees only its own session.
  - *In `serve`*, it isn't durable, and other clients (the `AgentClient`, a chat integration,
    the CLI) bypass it.
  - Examples with no home today: ownership and who may open or message a session; limits on
    concurrent sessions per user or agent; budgets and time limits across sessions; retention
    and cleanup; hooks when a session starts or ends (audit, billing).
- **Related weaknesses of the derived view:** membership is inferred from type and queue, so any
  workflow of that type on that queue is a session, and renaming either drops existing sessions
  from the list. Deleting an agent removes its sessions from the console, but "neither stops a
  running session" (0.13.0 release notes), so sessions can keep running unseen. Visibility is
  eventually consistent, which is why `start_session` describes a new session rather than
  listing it.
- **Suggested direction:** an explicit, pluggable session store that `start_session` goes
  through, as the registry already is (`--registry-store-endpoint`, a Nexus service), so
  policy has one durable place every client passes through. Options for hosting it without
  waking agent Workers: an entity workflow on `serve`'s own Worker (like the registry), a
  workflow run by Temporal's server-side system Worker (as WCI does), or an external store. A
  smaller step: stamp each session with search attributes (session marker, agent key, owner)
  at start, so membership is recorded rather than inferred.
- **Workaround:** none.

## Bugs

### 8. `serve` can't read payloads offloaded to S3

Checked against 0.16.0. Temporal caps a payload at about 2 MB, so the kit offloads oversized
payloads to external storage and leaves a reference in the history. Its docs say local disk is
for single-host development only, and a multi-host deployment, such as Workers on AgentCore,
should use `s3_payload_storage()`. Every client and Worker must use the same store.

`serve` can't be pointed at S3. It has no flag for storage, reads no environment variable for
it, and the `temporal.toml` profile holds only connection settings, so it always uses local disk.
`serve` decodes payloads to show a session (events, status, messages), so once a Worker offloads
one to S3, the UI fails for that session. Unlike the Temporal UI, it can't fall back to showing
the reference. It only shows up once a session has a payload over the threshold.

- **In code it works:** `create_agent_kit_app(large_payload_offload=...)` takes the storage, so a
  script that builds the app with `s3_payload_storage()` and runs it under uvicorn can replace
  `serve`. That means re-creating what `serve` does (loading `agents.toml`, async startup).
- **Workaround:** `large_payload_offload=None` on the Workers, so an oversized payload fails
  loudly instead of being offloaded.
- **Suggested fix:** a storage option on `serve`, such as `--payload-bucket`, or a setting in
  `temporal.toml` or the environment.

### 9. `subagent_toolset` tools fail from an OpenAI Agents SDK parent

Every generated `<key>_<handler>` tool fails with "takes 1 positional argument but 2 were given":
the tool's signature has two parameters, its body takes one plus `**kwargs`, and the OpenAI
Agents SDK adapter passes arguments positionally. Still present in 0.16.0: reproduced with the
SDK's own `to_call_args`, which passes `<key>_ask` two positional arguments.

- **Workaround:** `order_support/keyword_tools.py` makes the parameters keyword-only.
- **Suggested fix:** declare the parameters `KEYWORD_ONLY` in the signature `subagent_toolset`
  builds for each tool.

### 10. The Strands plugin doesn't pass `opentelemetry` through the sandbox

Strands starts OpenTelemetry spans inside the workflow. On AgentCore, a span processor then
imports `opentelemetry` modules in the sandbox, and one reads `os.environ`, which fails the turn.
Locally there's no such processor, so it only shows on AgentCore. Still present in 0.16.0: the
Strands plugin's passthrough list has no `opentelemetry`, and our sandbox test fails with the
stock runner ("Cannot access os.environ.get from inside a workflow").

- **Workaround:** every Worker uses `order_support/hosted_agents.py`'s `workflow_runner()`, a sandbox that passes
  `opentelemetry` through.
- **Suggested fix:** add `opentelemetry` to the modules the Strands plugin passes through.

### 11. The UI timeline drops a reused subagent's actions on later turns

Seen 2026-11-24 in the order-support demo. The Concierge starts Shipping on the first prompt and
reuses it on a later prompt. On that later prompt, the UI's log shows the Shipping subagent, but
the timeline doesn't show any of its actions (tool calls, approvals). Still present in 0.16.0
(seen again 2026-12-13).

- **The server side is fine.** `order_support/tests/test_subagent_reuse_e2e.py` reads the merged
  stream (`AgentClient.attach`, what `serve` gives the UI). The child's second-turn events are
  there both when resuming from the offset after turn 1, as the UI does after sending a prompt,
  and when replaying from 0. So it isn't `subagent_signals.py` (gap 1) or the stream merge.
- **Cause unknown.** We suspected `apps/ui/src/lib/state/replayTimeline.ts`: it nests a child's
  events under a parent turn only for a subagent it has "observed", from its
  `subagent_started`, which is published only in the turn that started the child. A stream
  resumed for a later turn doesn't carry it. But reloading the page, which replays from 0 and
  so includes `subagent_started`, doesn't bring the actions back (checked 2026-12-13 on
  0.16.0). So that isn't the cause, or not the whole cause.
- **Workaround:** none in the UI; the log still lists the events. Starting a new specialist on
  each prompt would avoid the gap, but it would lose the specialist's conversation, which auto
  mode judges calls against.

### 12. The UI asks a person to approve a call that auto mode is still evaluating

Seen 2026-11-29 in the order-support demo. With auto mode on, every gated call briefly shows an
approval card with approve and deny buttons. If the evaluator then approves or rejects the call,
the card disappears. On our specialists the judge is a Bedrock call that takes a few seconds, so
the card is on screen long enough to look like a real request. Still present in 0.16.0 (checked
2026-12-13).

- **Cause:** two parts.
  - The harness publishes `tool_approval_requested` *before* it runs the evaluator, so a person
    can step in while the evaluator works (`auto_approval_evaluation_superseded` covers a person
    deciding first). That ordering is defensible for the protocol.
  - The UI renders an actionable card from `tool_approval_requested` until
    `tool_approval_resolved` (`apps/ui/src/lib/state/pendingRequests.ts`), whether or not an
    evaluation is running. That's the problem. The UI already receives
    `auto_approval_evaluation_started` and tracks an "evaluating" status elsewhere
    (`state/flowProjection.ts`, `state/replyStatus.ts`), so it has what it needs.
- **Why it matters:** it asks a person to decide something that is about to be decided for them,
  and invites them to race the evaluator. It also makes auto mode look broken in a demo: the
  prompt appears, then vanishes.
- **Suggested fix:** while an evaluation is in progress, don't present the card as a request.
  Show it as "being evaluated by `<evaluator>`" with no buttons, or with the buttons clearly
  secondary. Turn it into a request only when the evaluator escalates or fails.
- **Workaround:** none in the UI. A faster judge model (`ORDER_JUDGE_MODEL_ID` on the specialist
  runtimes) shrinks the window.

## Rough edges

### 13. A handler's failure reaches the UI as `str(e)` only

The harness catches a handler's exception and publishes only `str(e)` as
`message_handler_error`. The workflow history shows no failure. That's what made 10 hard to
find. Still present in 0.16.0: the event has only a `message` field, and the kit logs nothing
(`agent_workflow.py`, `_run_participant`).

- **Workaround:** `order_support/specialist.py` logs the traceback before re-raising.
- **Suggested fix:** log the exception with its traceback where the kit catches it, and add
  the exception type to the event.
