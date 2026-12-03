from quark.agent import Agent
from quark.compact import compact_now, estimate_tokens, maybe_compact, summarize_abandoned_branch
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import ToolRegistry


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)
        self.calls: list[list[Message]] = []

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        self.calls.append(messages)
        return self._responses.pop(0)


def make_session(tmp_path, monkeypatch, name="compact-test") -> Session:
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    return Session(name)


def complete_turn(user_text: str, assistant_text: str) -> list[Message]:
    return [
        Message(role="user", content=user_text),
        Message(role="assistant", content=assistant_text),
    ]


def test_estimate_tokens_grows_with_content():
    short = [Message(role="user", content="hi")]
    long = [Message(role="user", content="x" * 4000)]
    assert estimate_tokens(long) > estimate_tokens(short)


def test_maybe_compact_noop_under_threshold():
    messages = complete_turn("hi", "hello") * 5
    provider = FakeProvider([])

    result = maybe_compact(messages, provider, threshold=1_000_000)

    assert result == messages
    assert provider.calls == []


def test_maybe_compact_noop_without_enough_turns():
    # Only 2 complete turns; keep_recent_turns=3 means nothing safe to cut yet.
    messages = complete_turn("hi", "hello") + complete_turn("again", "hi again")
    provider = FakeProvider([])

    result = maybe_compact(messages, provider, threshold=0, keep_recent_turns=3)

    assert result == messages
    assert provider.calls == []


def test_maybe_compact_merges_summary_into_first_kept_message():
    turns = [complete_turn(f"msg {i}", f"reply {i}") for i in range(5)]
    messages = [m for turn in turns for m in turn]
    provider = FakeProvider([CompletionResult(content="summary of earlier turns")])

    result = maybe_compact(messages, provider, threshold=0, keep_recent_turns=2)

    # 5 turns, keep 2 -> the last 2 turns (4 messages) are kept as-is except the
    # first of them gets the summary folded into its content.
    assert len(result) == 4
    assert result[0].role == "user"
    assert "summary of earlier turns" in result[0].content
    assert "msg 3" in result[0].content  # original content preserved
    assert [m.content for m in result[1:]] == ["reply 3", "msg 4", "reply 4"]
    # exactly one summarization call was made, with no tools
    assert len(provider.calls) == 1


def test_maybe_compact_keeps_role_sequence_alternation_safe():
    # Build a session including a tool-calling turn, to make sure compaction
    # never cuts mid-tool-call.
    messages = [
        *complete_turn("turn 1", "reply 1"),
        Message(role="user", content="turn 2"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="call-1", name="read_file", arguments={"path": "a.txt"})],
        ),
        Message(role="tool", content="file contents", tool_call_id="call-1", name="read_file"),
        Message(role="assistant", content="reply 2"),
        *complete_turn("turn 3", "reply 3"),
        *complete_turn("turn 4", "reply 4"),
    ]
    provider = FakeProvider([CompletionResult(content="summary")])

    result = maybe_compact(messages, provider, threshold=0, keep_recent_turns=2)

    # Kept tail must start with a role="user" message (never mid-tool-call).
    assert result[0].role == "user"
    assert "summary" in result[0].content


def test_agent_compacts_automatically_when_threshold_exceeded(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    # Pre-seed a long history: 5 complete turns of long-ish messages.
    for i in range(5):
        session.append(Message(role="user", content=f"question {i} " + "x" * 200))
        session.append(Message(role="assistant", content=f"answer {i} " + "y" * 200))

    provider = FakeProvider(
        [
            CompletionResult(content="summary of the earlier questions"),  # compaction call
            CompletionResult(content="final answer"),  # the actual step() call
        ]
    )
    agent = Agent(
        provider=provider,
        tools=ToolRegistry(),
        session=session,
        compact_threshold=50,  # tiny threshold, guaranteed to trigger
    )

    reply = agent.step("one more question")

    assert reply == "final answer"
    # session should now be much shorter: compacted tail + the new turn
    assert len(session.messages) < 12
    assert any("summary of the earlier questions" in m.content for m in session.messages)


def test_agent_collapses_a_repeated_read_before_trimming(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="collapse-test")
    session.append(Message(role="user", content="read a.py"))
    session.append(
        Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a.py"})])
    )
    session.append(Message(role="tool", content="old content " + "x" * 300, tool_call_id="1", name="read_file"))
    session.append(Message(role="assistant", content="here it is " + "y" * 300))

    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="2", name="read_file", arguments={"path": "a.py"})]),
            CompletionResult(content="done"),
        ]
    )
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session, compact_threshold=50)

    agent.step("read a.py again")

    old_read = next(m for m in session.messages if m.tool_call_id == "1")
    assert old_read.content == "[superseded: read_file was called again later for 'a.py']"


def test_agent_compact_threshold_zero_disables_compaction(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="no-compact")
    for i in range(5):
        session.append(Message(role="user", content=f"question {i} " + "x" * 200))
        session.append(Message(role="assistant", content=f"answer {i} " + "y" * 200))

    provider = FakeProvider([CompletionResult(content="final answer")])
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session, compact_threshold=0)

    agent.step("one more question")

    # No compaction call was made — only the real step() call.
    assert len(provider.calls) == 1


def test_compact_now_noop_on_empty_history():
    provider = FakeProvider([])

    result = compact_now([], provider)

    assert result == []
    assert provider.calls == []


def test_compact_now_collapses_everything_into_one_summary_message():
    turns = [complete_turn(f"msg {i}", f"reply {i}") for i in range(3)]
    messages = [m for turn in turns for m in turn]
    provider = FakeProvider([CompletionResult(content="the whole conversation, summarized")])

    result = compact_now(messages, provider)

    assert len(result) == 1
    assert result[0].role == "assistant"
    assert "the whole conversation, summarized" in result[0].content
    assert len(provider.calls) == 1
    # No tools were passed to the summarization call.
    assert provider.calls[0] == [Message(role="user", content="\n".join(
        [
            "User: msg 0", "Assistant: reply 0",
            "User: msg 1", "Assistant: reply 1",
            "User: msg 2", "Assistant: reply 2",
        ]
    ))]


def test_summarize_abandoned_branch_returns_none_for_an_empty_branch():
    provider = FakeProvider([])

    assert summarize_abandoned_branch([], provider) is None
    assert provider.calls == []


def test_summarize_abandoned_branch_asks_the_model_and_returns_its_answer():
    messages = complete_turn("try adding CSV export", "I added it, but the test for empty files fails")
    provider = FakeProvider([CompletionResult(content="Was adding CSV export; a test for empty files fails.")])

    summary = summarize_abandoned_branch(messages, provider)

    assert summary == "Was adding CSV export; a test for empty files fails."
    assert len(provider.calls) == 1


def test_summarize_abandoned_branch_returns_none_for_an_empty_reply():
    messages = complete_turn("hi", "hello")
    provider = FakeProvider([CompletionResult(content="")])

    assert summarize_abandoned_branch(messages, provider) is None


def test_compact_now_result_alternates_safely_with_next_user_message():
    # The summary message must be role="assistant" so the agent's next
    # `session.append(Message(role="user", ...))` keeps strict alternation.
    messages = complete_turn("hi", "hello")
    provider = FakeProvider([CompletionResult(content="summary")])

    result = compact_now(messages, provider)

    assert result[-1].role == "assistant"


def test_head_and_tail_keeps_both_ends():
    from quark.compact import head_and_tail

    text = "A" * 50 + "B" * 50
    out = head_and_tail(text, 20)
    assert out.startswith("A" * 10) and out.endswith("B" * 10)
    assert "80 characters omitted" in out
    assert head_and_tail("short", 20) == "short"


def test_threshold_for_window_reserves_reply_room():
    from quark.compact import threshold_for_window

    assert threshold_for_window(200_000) == 200_000 - 16_384
    assert threshold_for_window(8_000) == 6_000


def test_maybe_compact_moves_cut_to_fit_recent_token_budget():
    big = complete_turn("q" * 4000, "a" * 4000)
    messages = complete_turn("old", "old reply") + big + big + complete_turn("last", "reply")
    provider = FakeProvider([CompletionResult(content="summary")])

    result = maybe_compact(messages, provider, threshold=0, keep_recent_turns=3, keep_recent_tokens=100)

    assert len(result) == 2
    assert result[0].content.startswith("[Earlier conversation summary]\nsummary")
    assert result[0].content.endswith("last")


def test_trim_old_tool_outputs_only_under_pressure_and_keeps_recent():
    from quark.compact import trim_old_tool_outputs

    messages = [
        Message(role="user", content="go"),
        Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file")]),
        Message(role="tool", content="x" * 5000, tool_call_id="1", name="read_file"),
        Message(role="assistant", tool_calls=[ToolCall(id="2", name="read_file")]),
        Message(role="tool", content="y" * 5000, tool_call_id="2", name="read_file"),
    ]

    assert trim_old_tool_outputs(messages, threshold=1_000_000, keep_last=2) == messages

    trimmed = trim_old_tool_outputs(messages, threshold=0, keep_last=2)
    assert len(trimmed[2].content) < 1100 and trimmed[2].tool_call_id == "1"
    assert trimmed[4].content == "y" * 5000


def test_summary_transcript_shortens_tool_outputs_and_passes_focus():
    provider = FakeProvider([CompletionResult(content="s")])
    messages = [
        Message(role="user", content="go"),
        Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file")]),
        Message(role="tool", content="z" * 10_000, tool_call_id="1", name="read_file"),
        Message(role="assistant", content="done"),
    ]

    compact_now(messages, provider, focus="the parser")

    sent = provider.calls[0][0].content
    assert len(sent) < 3_000
    assert "focus on: the parser" in sent


def test_collapse_superseded_tool_outputs_only_under_pressure_and_keeps_recent():
    from quark.compact import collapse_superseded_tool_outputs

    messages = [
        Message(role="user", content="go"),
        Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a.py"})]),
        Message(role="tool", content="x" * 5000, tool_call_id="1", name="read_file"),
        Message(role="assistant", tool_calls=[ToolCall(id="2", name="read_file", arguments={"path": "a.py"})]),
        Message(role="tool", content="y" * 5000, tool_call_id="2", name="read_file"),
    ]

    assert collapse_superseded_tool_outputs(messages, threshold=1_000_000, keep_last=2) == messages

    # Under pressure, but both occurrences are within the recent window: untouched.
    assert collapse_superseded_tool_outputs(messages, threshold=0, keep_last=5) == messages

    collapsed = collapse_superseded_tool_outputs(messages, threshold=0, keep_last=2)
    assert collapsed[2].content == "[superseded: read_file was called again later for 'a.py']"
    assert collapsed[2].tool_call_id == "1"
    assert collapsed[4].content == "y" * 5000  # the later, still-current read is kept in full


def test_collapse_superseded_tool_outputs_ignores_different_paths_and_tools():
    from quark.compact import collapse_superseded_tool_outputs

    messages = [
        Message(role="user", content="go"),
        Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a.py"})]),
        Message(role="tool", content="x" * 5000, tool_call_id="1", name="read_file"),
        Message(role="assistant", tool_calls=[ToolCall(id="2", name="read_file", arguments={"path": "b.py"})]),
        Message(role="tool", content="y" * 5000, tool_call_id="2", name="read_file"),
        Message(role="assistant", tool_calls=[ToolCall(id="3", name="search_files", arguments={"path": "a.py"})]),
        Message(role="tool", content="z" * 5000, tool_call_id="3", name="search_files"),
        Message(role="assistant", content="done"),
    ]

    collapsed = collapse_superseded_tool_outputs(messages, threshold=0, keep_last=1)

    # Different path, and search_files isn't collapsible at all: both stay in full.
    assert collapsed[2].content == "x" * 5000
    assert collapsed[4].content == "y" * 5000
    assert collapsed[6].content == "z" * 5000
