# ABOUTME: Guards the openai SDK pin (<3.67): openai 3.67 added a media user message type that,
# on the deployed runtime, wins the input-item union for plain-text user messages.

import openai.types.responses as responses


def test_input_items_have_no_media_user_message_type() -> None:
    # With ResponseMediaUserMessageParam in the union, the model activity on AgentCore decoded a
    # plain-text user message as that type: its content became a lazy iterator over the string's
    # characters, and every model call failed with "7 validation errors for ValidatorIterator".
    # Not reproducible locally with the same package versions. Remove the pin in pyproject.toml
    # (and this test) once an Agent Kit release is verified on AgentCore with openai>=3.67.
    assert not hasattr(responses, "ResponseMediaUserMessageParam")
