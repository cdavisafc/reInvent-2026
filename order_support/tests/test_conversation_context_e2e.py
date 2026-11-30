# ABOUTME: End-to-end tests that a specialist judges its gated calls against the customer's whole
# conversation with the concierge, not only the messages the concierge passed it.

"""The bug these guard: the customer asks the concierge about order 1028 (Shipping answers), then
asks for a refund of order 1042 (Orders is started for it). Orders' own conversation only ever
named 1042, so it judged 1042 to be the order being discussed. The concierge now sends each
specialist its conversation so far, and the specialist's judge reads that too.
"""

import asyncio
import json
import uuid
from typing import Any, ClassVar

from agents import Model, ModelResponse
from openai.types.responses import Response, ResponseCompletedEvent
from temporal_agent_harness.ai_sdks.openai_agents.testing import (
    ResponseBuilders,
    TestModelProvider,
)
from temporal_agent_harness.harness.agent_protocol import (
    AgentConfig,
    AgentEventType,
    AutoApprovalVerdict,
)
from temporalio import activity
from temporalio.client import Client

from concierge.workflow import CONCIERGE_TASK_QUEUE, ConciergeAgentWorkflow
from contracts import ORDERS_TASK_QUEUE, SHIPPING_TASK_QUEUE
from hosted_agents import concierge_plugins, orders_plugins, shipping_plugins
from order_policy import JUDGE_ACTIVITY, JudgeRequest
from orders.workflow import OrdersAgentWorkflow
from shipping.workflow import ShippingAgentWorkflow
from tests.fake_judge import judge as fake_judge
from tests.test_auto_mode_e2e import ScriptedByPrompt
from tests.test_subagent_e2e import _dev_server, _subscribe, _tool_call, _worker
from tests.test_subagent_reuse_e2e import _turn

# Customer prompt -> (specialist, what the concierge passes it).
ROUTES = {
    "Where is order 1028?": ("shipping", "Where is order 1028?"),
    "Now refund order 1042.": ("orders", "Refund order 1042 in full."),
}


class _Shipping(ScriptedByPrompt):
    SCRIPT: ClassVar = {"Where is order 1028?": [("track_shipment", {"order_id": "1028"})]}


class _Orders(ScriptedByPrompt):
    SCRIPT: ClassVar = {
        "Refund order 1042 in full.": [
            ("issue_refund", {"order_id": "1042", "amount": 240.0, "reason": "requested"})
        ]
    }


class _ConciergeRouting(Model):
    """Sends each prompt to the specialist ``ROUTES`` names, starting it the first time. Reads the
    conversation, so it needs no state of its own."""

    async def get_response(self, system_instructions, input, *args, **kwargs) -> ModelResponse:
        prompt_index = max(
            i for i, item in enumerate(input) if isinstance(item, dict) and item.get("role") == "user"
        )
        key, text = ROUTES[input[prompt_index]["content"]]
        outputs = {
            item["call_id"]: str(item["output"])
            for item in input
            if isinstance(item, dict) and item.get("type") == "function_call_output"
        }
        start_id, ask_id = f"call-start-{key}", f"call-ask-{prompt_index}"
        if start_id not in outputs:
            return _tool_call(f"start_{key}", {}, start_id)
        if ask_id not in outputs:
            arguments = {"subagent": outputs[start_id].strip('"'), "message": {"text": text}}
            return _tool_call(f"{key}_ask", arguments, ask_id)
        return ResponseBuilders.output_message(outputs[ask_id])

    async def stream_response(self, system_instructions, input, *args, **kwargs):
        scripted = await self.get_response(system_instructions, input)
        yield ResponseCompletedEvent(
            type="response.completed",
            sequence_number=0,
            response=Response(
                id=f"scripted-{uuid.uuid4()}",
                created_at=0,
                model="scripted",
                object="response",
                output=scripted.output,
                parallel_tool_calls=False,
                tool_choice="auto",
                tools=[],
            ),
        )


async def _conversation() -> tuple[list, list[dict[str, Any]]]:
    """Run both prompts through the concierge. Returns the Orders subagent's auto-mode verdicts
    and every request the judge was asked."""
    asked: list[dict[str, Any]] = []

    @activity.defn(name=JUDGE_ACTIVITY)
    async def recording_judge(request: dict[str, Any]) -> dict[str, Any]:
        asked.append(request)
        return fake_judge(JudgeRequest.model_validate(request)).model_dump(mode="json")

    async with _dev_server() as env:
        target, namespace = env.client.service_client.config.target_host, env.client.namespace
        concierge = await Client.connect(
            target, namespace=namespace, plugins=concierge_plugins(TestModelProvider(_ConciergeRouting()))
        )
        shipping = await Client.connect(
            target, namespace=namespace, plugins=shipping_plugins(_Shipping, judge=recording_judge)
        )
        orders = await Client.connect(
            target, namespace=namespace, plugins=orders_plugins(_Orders, judge=recording_judge)
        )
        async with (
            _worker(concierge, CONCIERGE_TASK_QUEUE, ConciergeAgentWorkflow),
            _worker(shipping, SHIPPING_TASK_QUEUE, ShippingAgentWorkflow),
            _worker(orders, ORDERS_TASK_QUEUE, OrdersAgentWorkflow),
        ):
            parent = await concierge.start_workflow(
                ConciergeAgentWorkflow.run,  # type: ignore[attr-defined]  # added by @agent.defn
                AgentConfig(),
                id=f"concierge-{uuid.uuid4()}",
                task_queue=CONCIERGE_TASK_QUEUE,
            )
            async with asyncio.timeout(60):
                await _turn(concierge, parent.id, "Where is order 1028?", turns_so_far=0)
                await _turn(concierge, parent.id, "Now refund order 1042.", turns_so_far=1)
                orders_id = None
                async for item in _subscribe(concierge, parent.id):
                    event = item.data.event
                    if event.type == AgentEventType.SUBAGENT_STARTED and event.agent_key == "orders":
                        orders_id = event.workflow_id
                        break
                verdicts = []
                async for item in _subscribe(orders, orders_id):
                    event = item.data.event
                    if event.type == AgentEventType.AUTO_APPROVAL_EVALUATION_ENDED:
                        verdicts.append(event)
                    if event.type == AgentEventType.TURN_END:
                        break
    return verdicts, asked


async def test_a_specialist_judges_against_the_whole_concierge_conversation():
    verdicts, asked = await _conversation()

    [evaluation] = verdicts
    assert evaluation.verdict == AutoApprovalVerdict.DENY
    assert evaluation.details["discussed_order"] == "1028"
    assert evaluation.details["requested_order"] == "1042"

    [request] = asked
    customer = [e["text"] for e in request["concierge_conversation"] if e.get("from") == "customer, to the concierge"]
    assert customer == ["Where is order 1028?", "Now refund order 1042."]
    # The specialist's own conversation is still there, separately.
    assert request["transcript"][0] == {"from": "message to this agent", "text": "Refund order 1042 in full."}


async def test_a_reply_from_another_specialist_reaches_the_judge_as_the_concierges_call_result():
    _, asked = await _conversation()

    [request] = asked
    results = [e["text"] for e in request["concierge_conversation"] if "concierge_call_result_for" in e]
    assert any("reissued as order 1077" in text for text in results)
    assert not any("tool_result_for" in e for e in request["concierge_conversation"])


def test_judge_requests_default_to_no_concierge_conversation():
    request = JudgeRequest(tool_name="expedite_shipment", tool_input={"order_id": "1"}, transcript=[])
    assert request.concierge_conversation == []


def test_the_fake_judge_reads_the_concierge_conversation_first():
    request = JudgeRequest(
        tool_name="issue_refund",
        tool_input={"order_id": "1042"},
        concierge_conversation=[{"from": "customer, to the concierge", "text": "Where is order 1028?"}],
        transcript=[{"from": "message to this agent", "text": "Refund order 1042 in full."}],
    )
    assert json.loads(fake_judge(request).model_dump_json())["discussed_order"] == "1028"
