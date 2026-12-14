# Temporal agents on Amazon Bedrock AgentCore

Agents whose Temporal Workers run as
[Temporal Serverless Workers](https://docs.temporal.io/serverless-workers) on
[Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime.html).
Temporal Cloud invokes the runtime when work arrives, and the Worker drains and scales to zero when
it goes idle.

| Example | What it is |
|---|---|
| [`react_agent/`](react_agent/) | The temporal-agent-harness ReAct agent (OpenAI Agents SDK): weather tools plus a human-in-the-loop `ask_user` tool. **Still on Agent Kit 0.11.0**; runs on released temporalio |
| [`react_agent_sessions/`](react_agent_sessions/) | The same ReAct agent with prerelease **activity sessions**: a workflow's activities run on its own Worker (one AgentCore session per workflow). Needs locally built temporalio wheels |
| [`order_support/`](order_support/) | An OpenAI Agents SDK concierge calling two Strands (Claude on Bedrock) specialists, Shipping and Orders & Refunds, as Agent Kit subagents, each on its own AgentCore runtime with activity sessions. Mock store data; needs locally built temporalio wheels |
| [`agent_status/`](agent_status/) | A local status page for all of the above that run on AgentCore with a session heartbeat: one section per agent (task queue, from `agents.toml`) showing whether each session's Worker is polling and whether its AgentCore session is alive. Owns the shared DynamoDB heartbeat table |

Each example is a self-contained uv project and AgentCore project. The CodeZip build zips the
example's directory, so run its scripts from inside it.

## Running the demo with every agent

One UI can list the ReAct agent and the three order-support agents together: `serve` takes several
`agents.toml` registries and merges them. Each agent's Worker runs on AgentCore, so first deploy
`react_agent_sessions/` and `order_support/` as their READMEs describe. Both use the same Temporal
namespace and the shared heartbeat table from `agent_status/`.

With `TEMPORAL_ADDRESS` / `TEMPORAL_NAMESPACE` / `TEMPORAL_API_KEY` (or a `temporal.toml`
profile) and AWS credentials exported, run each of these in its own terminal:

| Process | Command | Port |
|---|---|---|
| Web UI + HTTP API, every agent | `cd order_support && uv run temporal-agent-kit serve ../react_agent_sessions/agents.toml agents.toml --port 8000` | 8000 |
| Status page | `cd agent_status && uv run python status_page.py` | 8100 |
| ReAct terminal client (optional, to answer `ask_user`) | `cd react_agent_sessions && uv run python client.py` | none |

Open http://localhost:8000. Don't run
`order_support`'s local `local_worker.py` alongside: it would compete with AgentCore for the queues.

An agent session open in the UI keeps that agent's Worker running: the UI polls the session's
event stream, and the workflow answers each poll on a Worker. To watch Workers drain and sessions
end, close the session's tab. A tab that's in front in a hidden or minimised window still counts as
open.

`serve` registers the agents in both registries as it starts, and its registry persists across
restarts: starting it with fewer files doesn't remove agents. To remove one, use
`cd order_support && uv run temporal-agent-kit agents list|retire|delete`.

`docs/` holds research notes and plans:
- `docs/plans/react-agent-on-agentcore.md` records the porting decisions, and
  `docs/plans/react-agent-sessions-on-agentcore.md` the activity-sessions variant;
- `docs/research/agent-kit-serverless-gaps.md` indexes the agent kit problems we hit on
  serverless Workers.
