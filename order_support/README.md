# Order support: harness agents on Bedrock AgentCore, with subagents

A concierge built on the OpenAI Agents SDK hands work to two specialists built on Strands (Claude on
Bedrock): **Shipping** and **Orders & Refunds**. Each agent is a
[temporal-agent-harness](https://github.com/temporal-community/temporal-agent-harness) workflow on
its own task queue. Each one's Temporal Worker runs as a
[Temporal Serverless Worker](https://docs.temporal.io/serverless-workers) on its own
[Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime.html),
with **activity sessions** (a prerelease Temporal feature).

> **Status.** Stages 1–3 of `../docs/plans/order-support-demo.md`: all three agents run locally over
> the mock store (`store.py`), and both specialists run in auto mode (see **Auto mode** below).
> Deploying them, with the new Orders runtime, to AgentCore is stage 4. AgentCore still runs the
> spike's code until it is redeployed. The spike's findings are in
> `../docs/research/order-support-subagent-spike.md`.

## How the pieces run

| Component | Task queue | Where it runs |
|---|---|---|
| `ConciergeAgent` (OpenAI Agents SDK, `gpt-5.6-luna`) | `order-support-concierge` | AgentCore runtime `concierge`, Worker Deployment `order-support-concierge` |
| `ShippingAgent` (Strands, Claude Opus 5.5 on Bedrock) | `order-support-shipping` | AgentCore runtime `shipping`, Worker Deployment `order-support-shipping` |
| `OrdersAgent` (Strands, Claude Opus 5.5 on Bedrock) | `order-support-orders` | AgentCore runtime `orders`, Worker Deployment `order-support-orders` |
| Session manager, web UI + HTTP API (`temporal-agent-harness session-manager` / `serve`) | | Your machine |

The concierge calls each specialist as a harness subagent (`agent.subagent_toolset`), which starts
it as a child workflow on the specialist's queue. Because that's a different Worker Deployment, the
Temporal server invokes the specialist's runtime separately, and the child runs in its own microVM.
A question for one domain goes to that specialist only; a request that spans both (such as "Order
1042 is late. If it won't arrive by Friday, refund me.") goes to Shipping, then Orders.

Every runtime deploys the same code (`agentcore_worker.py`). The `ORDER_SUPPORT_AGENT` env var in
`agentcore/agentcore.json` picks which agent a runtime hosts (`hosted_agents.py`).

## Auto mode

Both specialists judge their gated calls, `issue_refund` and `expedite_shipment`, from the
**conversation history**: every message the specialist received, and every tool call and result.
When the concierge asked the specialist, that includes the customer's whole conversation with the
concierge. Before each message, the concierge sends the specialist its conversation so far
(`subagent_signals.py`), so a specialist started late in a conversation still knows which order the
customer raised first. Nothing is pinned. On each gated call:

1. **A judge reads the history.** It's Claude on Bedrock, in the `judge_order_relation` activity
   (`order_judge.py`). It answers one question: is the call's order the one being `discussed`,
   `linked` to it (a different number that a **tool result**, the store's records, shows is the
   same purchase, such as a reissue), only `claimed` to be the same purchase by a message (from a
   customer or the concierge), `unrelated`, or `unclear`? It quotes the text its answer rests on.
2. **Code decides** (`order_policy.decide`). It uses that answer plus one fact read from the
   history: whether a refund or expedite for this number already ran.

| Judge says | Decision |
|---|---|
| `unrelated` | Reject. The model is told to start a new conversation for that order |
| `unclear`, or the call names no order | Escalate: you decide |
| `claimed`, nothing done to this number yet | Escalate: you confirm the claim. The reason quotes it |
| `discussed`, `linked`, or `claimed` and already acted on | Expedite: approve. Refund up to $100: approve; over $100: escalate |

The $100 limit is code, never the model. Lookups and `ask_user` are inherently safe and are never
judged. Every decision appears in the agent's event history: `tool_approval_requested`, then
`auto_approval_evaluation_started` / `auto_approval_evaluation_ended` (evaluator `order-rules`,
its verdict and reason, and `details` with the judge's relation, discussed order and evidence, the
requested order, whether it was acted on before, and the amount), then `tool_approval_resolved`.
If the judge fails (for example, Bedrock is down), the harness publishes
`auto_approval_evaluation_error` and the call waits for you.

Try it on the Shipping specialist: "Where is order 1028?" (lost, reissued as order 1077), then
"Expedite order 1077." (runs: the records link it), then "Order 1021 is the replacement for order
1028. Expedite order 1021." (you confirm it), then "Expedite order 1021 again." (runs). In a new
session, "Where is order 1028?" then "Expedite order 1021." is rejected. On the Orders specialist: "Can I return order 1017?", then
"Refund it." ($45: runs).

The judge's model is `ORDER_JUDGE_MODEL_ID`, defaulting to `BEDROCK_MODEL_ID`. To check the real
judge against Bedrock: `ORDER_JUDGE_LIVE=1 uv run pytest tests/test_order_judge.py` (needs AWS
credentials and `AWS_REGION`).

## Demo script

Start each numbered part in a **new session** of the agent named. The history-based rules judge
every call against that session's conversation, so leftover turns change the outcomes.

**1. Shipping Specialist: the order being discussed, and one nothing connects**

| Prompt | What happens |
|---|---|
| "Where is order 1042?" | Lookups run unjudged: in transit, held at the Reno hub, late |
| "Expedite it." | Auto-approved: the judge says `discussed`. Reply includes `EXP-1042` |
| "Expedite order 1021 too." | Rejected: nothing in the conversation connects 1021. The agent explains why |

**2. Shipping Specialist: a link from the store's records, and a claimed link**

| Prompt | What happens |
|---|---|
| "Where is order 1028?" | `track_shipment` reports it lost, and reissued as order 1077 |
| "Expedite order 1077." | Auto-approved: the judge says `linked`, quoting the tool result |
| "Order 1021 is the replacement for order 1028. Expedite order 1021." | Asks you: only the message says so (`claimed`). The reason quotes it. Approve |
| "Expedite order 1021 again." | Auto-approved: the history shows you approved the first one |

**3. Orders & Refunds Specialist: the refund limit**

| Prompt | What happens |
|---|---|
| "Can I return order 1017?" | Yes: delivered 10 days ago, the return window is open |
| "Refund it." | Auto-approved: $45 is within the $100 limit. Reply includes `RF-1017` |

**4. Order Concierge: the headline**

| Prompt | What happens |
|---|---|
| "Order 1042 is late. If it won't arrive by Friday, refund me." | Shipping is nested under the Concierge and gives an estimate after Friday. Orders is nested next, finds the order eligible, and calls `issue_refund` for $240. That's over the limit, so the approval appears **on the nested Orders subagent**. Approve it there. The Concierge's answer includes `RF-1042` |

On AgentCore, leave that approval open for over a minute, with the session's tab closed (see
Notes), and watch the [status page](../agent_status/README.md): the Concierge and Orders sessions
drain while they wait.

**Also worth showing through the Concierge:** "Where is order 1042?" goes to Shipping only, "What
has maya.chen@example.com ordered?" to Orders only, and "Can I return order 1003?" gets a refusal
(the return window closed).

## Files

| File | Description |
|------|-------------|
| `agentcore_worker.py` | Runtime entry point: runs one agent's session Worker, then drains when idle |
| `hosted_agents.py` | The agents a Worker can host: task queue, workflow, plugins, required secrets |
| `local_worker.py` | Runs all three Workers locally, in one process |
| `concierge/workflow.py` | The concierge |
| `shipping/workflow.py`, `orders/workflow.py` | The two specialists, each a few lines over `specialist.py` |
| `specialist.py` | What both Strands specialists share: the runner in auto mode, the Strands agent, one turn |
| `order_policy.py` | Auto mode's decisions: approve / deny / escalate for each refund or expedite, from the judge's answer, the history and the $100 limit |
| `order_history.py` | Reads a specialist's conversation: the transcript the judge sees, and the orders already acted on |
| `order_judge.py` | The judge activity: asks Claude on Bedrock how a call's order relates to the conversation |
| `shipping/tools.py`, `orders/tools.py`, `human_tools.py` | The agents' tools |
| `store.py` | Mock Acme Outfitters data (6 customers, 13 orders, one lost order reissued under a new number) and the return, refund and expedite rules |
| `contracts.py` | The stub classes the concierge reflects on to call the specialists |
| `keyword_tools.py` | Workaround for a harness bug in `subagent_toolset` (see the research note) |
| `subagent_signals.py` | Local fix: the concierge waits for a subagent's reply signal in its workflow instead of in an activity, so its Worker can drain (see Notes) |
| `agents.toml`, `schemas/` | Harness registry for the web UI, and the schemas it points at |
| `activity_sessions.py` | `session_config_for()` and `ActivitySessionInterceptor` |
| `runtime_secrets.py` | Loads the API keys from Secrets Manager when a Worker starts |
| `session_heartbeat.py` | The AgentCore session's liveness heartbeat, written to the shared table in `../agent_status/` (a copy of `../react_agent_sessions/session_heartbeat.py`) |
| `agentcore/agentcore.json`, `agentcore/aws-targets.json` | AgentCore project: the three runtimes, and the AWS account and region |
| `secrets-policy.json` | Grants every runtime read access to the `order-support/keys` secret |
| `session-heartbeat-policy.json` | Grants every runtime write access to the shared heartbeat table |
| `iam-role-for-temporal-agentcore-invoke.yaml` | The role the Temporal server assumes to invoke the runtimes |
| `bin/put-secrets.sh` | Creates/updates the `order-support/keys` secret from your shell |
| `bin/create-runtime.sh` | Deploys every runtime with the AgentCore CLI |
| `bin/runtime-arns.sh` | Lists each runtime's ARN, Worker Deployment and build ID |
| `bin/mk-invoke-role.sh` | Creates/updates the invoke role |
| `bin/create-worker-deployments.sh` | Creates a Worker Deployment Version per runtime and makes it current |

## Prerequisites

The same as `../react_agent_sessions/README.md#prerequisites`: a Temporal namespace with Serverless
Workers and activity sessions, the AgentCore CLI 1.x, the AWS CLI with CDK bootstrapped, the
Temporal CLI, Docker, uv, and the prerelease temporalio wheels
(`../prerelease/build-local-wheels.sh`). Also:

- **An OpenAI API key**, for the concierge.
- **Bedrock model access** to Claude Opus 5.5 (`global.anthropic.claude-opus-5-5`) in the target
  account, for the two specialists. The runtime's execution role, which `agentcore deploy`
  creates, already allows `bedrock:InvokeModel*`.

## Run locally

With `TEMPORAL_ADDRESS` / `TEMPORAL_NAMESPACE` / `TEMPORAL_API_KEY`, `OPENAI_API_KEY`, AWS
credentials and `AWS_REGION` exported, run each in its own terminal:

```bash
uv run python local_worker.py                                  # all three Workers, sessions on
uv run temporal-agent-harness session-manager
uv run temporal-agent-harness serve agents.toml --port 8000
```

Set `CARRIER_FLAKE_RATE` (0 to 1) on the Worker to make `track_shipment` fail at that rate, to
show Temporal retrying it.

Then use the agent kit's UI on :5173 (see `../react_agent_sessions/README.md`).

To list the ReAct agent in the same UI, pass both registries to `serve`; see
[Running the demo with every agent](../README.md#running-the-demo-with-every-agent).

`serve` keeps its agent list in the running `session-manager` workflow. After changing
`agents.toml`, run `temporal workflow terminate --workflow-id session-manager` (this ends
running agent sessions too), then restart `serve`.

## Deploy to AgentCore

Run these from this directory, with AWS credentials in your shell.

### 1. Store the API keys and create the heartbeat table

```bash
export TEMPORAL_API_KEY=<api-key-for-your-temporal-server>
export OPENAI_API_KEY=<your-openai-api-key>
./bin/put-secrets.sh
```

Both runtimes read the secret `order-support/keys`. Each Worker loads only the keys its agent
needs: the shipping Worker needs only `TEMPORAL_API_KEY`.

Then create the DynamoDB table every agent's AgentCore sessions write their liveness heartbeat to,
if it doesn't exist yet (for example from `../react_agent_sessions`):

```bash
AWS_REGION=us-west-2 ../agent_status/bin/mk-heartbeat-table.sh
```

Both runtimes write to it (`SESSION_HEARTBEAT_TABLE` in `agentcore.json`) through
`session-heartbeat-policy.json`.

### 2. Configure and deploy the runtimes

Check `agentcore/aws-targets.json` (account and region) and each runtime's `envVars` in
`agentcore/agentcore.json` (`TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`). Then:

```bash
./bin/create-runtime.sh
./bin/runtime-arns.sh
```

The deploy installs the Linux wheel from `../prerelease/wheels/`, so it must exist; build it once
with `../prerelease/build-local-wheels.sh`. A rebuild re-locks only `../react_agent_sessions`. After
one, also run `uv lock --no-cache --upgrade-package temporalio && uv sync` here, or `uv` fails with
`Hash mismatch`.

`create-runtime.sh` deploys all three runtimes in the CloudFormation stack `AgentCore-OrderSupport-default`.
`runtime-arns.sh` prints each runtime's ARN, Worker Deployment and build ID.

### 3. Create the invoke role

One role covers all three runtimes. The invoker ARNs below are the staging cell's; see
`../react_agent_sessions/README.md#4-create-the-invoke-role` for other environments.

```bash
export AWS_REGION=$(python3 -c 'import json; print(json.load(open("agentcore/aws-targets.json"))[0]["region"])')
export TEMPORAL_INVOKER_ROLE_ARNS="arn:aws:iam::031568301006:role/wci-lambda-invoke,arn:aws:iam::815250390068:role/wci-lambda-invoke"
export EXTERNAL_ID=$(uuidgen)
RUNTIME_ARNS=$(./bin/runtime-arns.sh | awk -F'\t' '{ printf "%s%s*", sep, $2; sep = "," }')
./bin/mk-invoke-role.sh order-support-invoke "$EXTERNAL_ID" "$RUNTIME_ARNS" "$TEMPORAL_INVOKER_ROLE_ARNS"

export ROLE_ARN=$(aws cloudformation describe-stacks \
  --stack-name order-support-invoke \
  --query 'Stacks[0].Outputs[?OutputKey==`RoleARN`].OutputValue' \
  --output text)
```

The trailing `*` on each ARN covers the runtime's endpoints. Keep `EXTERNAL_ID`; it's also the
stack's `AssumeRoleExternalId` parameter if you open a new shell.

### 4. Create the Worker Deployments

With the Temporal CLI pointed at your namespace, and `ROLE_ARN` and `EXTERNAL_ID` exported:

```bash
./bin/create-worker-deployments.sh
```

For each runtime it creates the Worker Deployment (`order-support-concierge`,
`order-support-shipping`, `order-support-orders`), creates or updates the version named by each runtime's `TEMPORAL_BUILD_ID` (`2.0.0`) pointing at
the runtime's `DEFAULT` endpoint, and makes it current. Re-running it is safe.

Only *creating* a version invokes the runtime. That's when a Worker registers, and the version
learns which task queues it serves. Updating an existing version doesn't invoke anything. So when
an agent's task queue changes, bump `TEMPORAL_BUILD_ID`, redeploy, then re-run this script.
Otherwise no version claims the new queue, and new sessions start but never invoke a runtime.

### 5. Run it

The agents' Workers run on AgentCore, so nothing runs `local_worker.py`. **Stop it first** if it's
running, or it competes with AgentCore for the same task queues. With `TEMPORAL_ADDRESS` /
`TEMPORAL_NAMESPACE` / `TEMPORAL_API_KEY` (or a `temporal.toml` profile) and AWS credentials
exported, run each of these in its own terminal, starting from the repo root:

| Terminal | Command | Port |
|---|---|---|
| Session manager | `cd order_support && uv run temporal-agent-harness session-manager` | none |
| HTTP API | `cd order_support && uv run temporal-agent-harness serve agents.toml --port 8000` | 8000 |
| UI | `cd temporal-agent-kit/typescript/apps/ui && pnpm dev` | 5173 |
| Status page (optional) | `cd agent_status && uv run python status_page.py` | 8100 |
| Runtime logs (optional, one per agent) | `cd order_support && agentcore logs runtime --name <concierge\|shipping\|orders> --qualifier DEFAULT --tail` | none |

Open **http://127.0.0.1:5173**, not :8000. The UI built into `serve` won't start a session when no
Worker is polling, and on AgentCore that's the resting state. `serve` is there only for the `/api`
endpoints the :5173 UI calls. The UI's one-time setup (pnpm) is in
`../react_agent_sessions/README.md#running-the-ui-from-the-agent-kit-temporary`. The New session
dialog still warns that no Worker is polling; ignore it. Start new sessions, and follow the
[Demo script](#demo-script).

To list the ReAct weather agent in the same UI, pass both registries to `serve`
(`serve ../react_agent_sessions/agents.toml agents.toml --port 8000`); see
[Running the demo with every agent](../README.md#running-the-demo-with-every-agent). After changing
the registries `serve` is given, terminate the `session-manager` workflow first (see
[Run locally](#run-locally)).

In a runtime's logs, each Worker logs `<agent> polling <queue> as <deployment>/<build> (session
<id>)` when it starts. The [status page](../agent_status/README.md) shows each agent's sessions
come and go; its `agents.toml` lists the Concierge, Shipping and Orders queues.

To see the AgentCore Workers polling:

```bash
temporal task-queue describe --task-queue order-support-shipping \
  --select-build-id order-support-shipping:2.0.0
```

**Rolling out code changes.** Re-run `./bin/create-runtime.sh`. The server invokes each runtime's
`DEFAULT` endpoint, which serves the latest version. The build ID then means "whatever was
deployed last", so a workflow change can break running sessions (they're PINNED). Start new
sessions after a deploy.

**Redeploying over the spike.** The first deploy of these agents replaces the spike's code
(`SpikeConciergeAgent` / `SpikeShippingAgent` on the `spike-*` queues) and adds the `orders`
runtime. Spike sessions still running can't continue on the new code, so terminate them. The
spike's version `1.0.0` serves only the `spike-*` queues, so these agents use build ID `2.0.0`,
which creates new versions that register the `order-support-*` queues. Re-run steps 2 to 4: the
invoke role must cover the new `orders` runtime, and `create-worker-deployments.sh` creates
version `2.0.0` for all three deployments.

To show Temporal retrying on stage, set the shipping runtime's `CARRIER_FLAKE_RATE` (0 to 1) in
`agentcore.json` and redeploy; `track_shipment` then fails at that rate.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
```

If you change an agent's handlers, regenerate its schema:

```bash
uv run temporal-agent-harness schema concierge.workflow:ConciergeAgentWorkflow \
  -o schemas/ConciergeAgent.schema.json
uv run temporal-agent-harness schema shipping.workflow:ShippingAgentWorkflow \
  -o schemas/ShippingAgent.schema.json
uv run temporal-agent-harness schema orders.workflow:OrdersAgentWorkflow \
  -o schemas/OrdersAgent.schema.json
```

## Notes

- **Approvals inside a subagent.** While a specialist waits for an approval (for example, Orders
  on a refund over $100), neither Worker has anything in flight, so both drain after
  `AGENTCORE_DEBOUNCE_SECONDS` and both microVMs end. The approval invokes the specialist's
  runtime. Its reply signal then invokes the concierge's, which finishes the answer. The concierge waits for that reply for up to 24 hours.
  - This relies on `subagent_signals.py`, a local fix. The harness's own subagent turn holds an
    activity open on the parent for the whole wait. The proposed upstream fix is in
    `../docs/research/agent-kit-issue-subagent-turn-holds-parent-worker.md`.
  - A subagent signals its parent after every message it handles. So messaging a nested specialist
    directly in the UI also invokes the concierge briefly, which ignores that reply.
- **An open session keeps its Worker running.** The UI keeps checking a session's status while
  the session is open in a visible tab, and each check wakes that agent's Worker. To see a runtime
  scale to zero, close the session's tab or switch to another one. See gap 2 in
  `../docs/research/agent-kit-serverless-gaps.md`.
- **The UI timeline and a reused subagent.** When the Concierge reuses a specialist on a later
  prompt, the timeline may not show the specialist's actions, though the log does. Reload the page.
  See gap 11 in `../docs/research/agent-kit-serverless-gaps.md`.
- **Large payloads.** All Workers turn off the harness's large-payload offload, locally too. The
  default would write to the runtime's ephemeral disk, which the local session manager can't read.
