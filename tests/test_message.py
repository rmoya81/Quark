from quark.message import Message, ToolCall


def test_message_roundtrip_through_dict():
    msg = Message(
        role="assistant",
        content="hi",
        tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a"})],
    )

    restored = Message.from_dict(msg.to_dict())

    assert restored.role == "assistant"
    assert restored.content == "hi"
    assert restored.tool_calls[0].name == "read_file"
    assert restored.tool_calls[0].arguments == {"path": "a"}


def test_message_defaults():
    msg = Message(role="user", content="hello")

    assert msg.tool_calls == []
    assert msg.tool_call_id is None
    assert msg.name is None
