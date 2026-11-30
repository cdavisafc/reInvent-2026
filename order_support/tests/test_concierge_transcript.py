# ABOUTME: Tests for turning the concierge's conversation (OpenAI Agents SDK input items) into the
# transcript entries a specialist's judge reads as the conversation before the specialist was asked.

from concierge.transcript import concierge_transcript

ITEMS = [
    {"role": "user", "content": "Where is order 1028?"},
    {
        "type": "function_call",
        "call_id": "c1",
        "name": "shipping_ask",
        "arguments": '{"subagent": "s1", "message": {"text": "Where is order 1028?"}}',
    },
    {
        "type": "function_call_output",
        "call_id": "c1",
        "output": '{"text": "Order 1028 was lost and reissued as order 1077."}',
    },
    {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Your order was lost; it was reissued as 1077."}],
    },
    {"role": "user", "content": [{"type": "input_text", "text": "Refund order 1042."}]},
]


def test_who_said_what_and_each_delegation_in_order():
    assert concierge_transcript(ITEMS) == [
        {"from": "customer, to the concierge", "text": "Where is order 1028?"},
        {
            "concierge_call": "shipping_ask",
            "id": "c1",
            "input": {"subagent": "s1", "message": {"text": "Where is order 1028?"}},
        },
        {"concierge_call_result_for": "c1", "text": '{"text": "Order 1028 was lost and reissued as order 1077."}'},
        {"from": "concierge", "text": "Your order was lost; it was reissued as 1077."},
        {"from": "customer, to the concierge", "text": "Refund order 1042."},
    ]


def test_items_with_nothing_to_read_are_skipped():
    reasoning = {"type": "reasoning", "id": "r1", "summary": []}
    assert concierge_transcript([reasoning]) == []


def test_unparseable_arguments_are_kept_as_text():
    call = {"type": "function_call", "call_id": "c2", "name": "orders_ask", "arguments": "not json"}
    assert concierge_transcript([call])[0]["input"] == "not json"


def test_long_results_are_shortened():
    output = {"type": "function_call_output", "call_id": "c1", "output": "x" * 5000}
    assert len(concierge_transcript([output])[0]["text"]) <= 2000
