from __future__ import annotations

import contextvars
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .checkpoints import CheckpointStore
    from .routing import Duo
    from .user_commands import UserCommand

from .compact import (
    CHARS_PER_TOKEN,
    DEFAULT_COMPACT_THRESHOLD,
    MAX_TOOL_OUTPUT_CHARS,
    collapse_superseded_tool_outputs,
    compact_within_turn,
    estimate_tokens,
    head_and_tail,
    keep_recent_tokens_for,
    threshold_for_window,
    maybe_compact,
    trim_old_tool_arguments,
    trim_old_tool_outputs,
)
from .attachments import expand_with_images
from .hooks import MAX_STOP_CONTINUATIONS, Hooks, current_hooks
from . import momentum
from .memory import MEMORY_TOOLS
from .message import OVERTHINKING_NUDGE, TRUNCATED_TEXT, Message, from_a_person
from .plugins import fire_hook, run_before_request_hooks, run_before_tool_call_hooks
from .pricing import session_usage_cost
from .secrets import redact_secrets
from .providers.base import OnDelta, Provider
from .session import Session
from .tools.base import ToolRegistry, output_audio, output_images
from .tools.cancel import Cancelled, current_cancel

def workspace_description(folder: Path) -> str:
    """One paragraph for the system prompt: the working folder and how the user reaches it."""
    import os
    import platform

    folder = folder.expanduser().resolve()
    system = {"Darwin": "macOS"}.get(platform.system(), platform.system() or os.name)
    extra = ""
    if system == "Linux":
        from .profile_setup import in_wsl

        if in_wsl():
            system = "Linux under WSL on Windows"
            distro = os.environ.get("WSL_DISTRO_NAME")
            if distro and str(folder).startswith("/") and not str(folder).startswith("/mnt/"):
                windows = "\\\\wsl.localhost\\" + distro + str(folder).replace("/", "\\")
                extra = f" From Windows the user opens it as {windows}."
    return (
        f"Working folder: {folder} ({system}). Relative paths in your tools are relative to it."
        f"{extra} When you tell the user where a file is, give the full path built from this "
        "folder; never a path you recall or guess."
    )


DEFAULT_SYSTEM_PROMPT = (
    "You are Quark, a lightweight AI agent. Use the available tools when they "
    "help you complete the user's request, then reply concisely. Work in as few "
    "turns as possible: issue every independent tool call you can right now "
    "(unrelated reads, edits to different files, a request to unlock a tool "
    "topic) in this same response instead of spreading them one per turn; trust "
    "file paths the user already gave you instead of re-listing directories to "
    "rediscover them; and verify with one check near the end rather than after "
    "every small change."
)

PLAN_PROMPT = (
    "Plan mode: you can only read, list and search files. Investigate what's relevant, "
    "then answer or propose changes: steps, affected files, interfaces and expected "
    "behavior. Don't write complete implementations or full patches; nothing is changed "
    "until the user switches to Build mode."
)

# remember/forget write only to ~/.quark/memory, never the workspace, so plan mode keeps them.
READ_ONLY_TOOLS = frozenset({"read_file", "list_dir", "search_files", "remember", "forget"})
# Tools that never change files: no checkpoint is taken before a response that only uses these.
NO_CHECKPOINT_TOOLS = READ_ONLY_TOOLS | {"web_search", "web_fetch", "request_tools", "load_skill"}
MODES = ("build", "plan", momentum.MODE)

# Model requests in one Build turn before Quark stops it. A guard against a runaway loop, not a
# budget: a real task (a parser to a spec, a multi-file fix) can take 60-100 steps, and stopping
# it half done leaves broken work. `--max-steps` changes it.
MAX_TOOL_ITERATIONS = 120
MAX_TOOL_CALLS_PER_RESPONSE = 16
MAX_INVALID_ROUNDS = 2
MAX_IDENTICAL_RESULTS = 3
# Rerunning the same command is often legitimate (running the tests again to show they aren't
# flaky, polling a build), so run_shell gets more room before an identical result stops the turn.
MAX_IDENTICAL_SHELL_RESULTS = 6
# Tools whose success changes the workspace: after one, repeating an earlier call is a fresh
# check, not a loop, so the count of identical results starts over.
STATE_CHANGING_TOOLS = frozenset({"write_file", "edit_file", "delete_file", "delete_directory", "spawn_agent"})
# Side agents asked for in the same response run at the same time, up to this many.
MAX_PARALLEL_SIDE_AGENTS = 4
# Audio formats sent as audio to models that hear it (Chat Completions `input_audio`).
HEARD_AUDIO_TYPES = frozenset({"audio/wav", "audio/mpeg"})
AUDIO_SUFFIXES = {"audio/wav": ".wav", "audio/mpeg": ".mp3", "audio/ogg": ".ogg", "audio/webm": ".webm",
                  "audio/flac": ".flac", "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/opus": ".opus"}


def _unattached(text: str, kind: str, count: int) -> str:
    """The MCP notes "[image 1 attached: ...]" for media the model won't get, reworded so it
    isn't told something is attached when it isn't."""
    for number in range(1, count + 1):
        text = text.replace(f"[{kind} {number} attached: ", f"[{kind} {number}, not attached: ")
    return text


def _transcript_of(clip: dict, voice) -> str:
    """"transcript: ..." for an audio clip, through the voice-note engine, or why not."""
    import base64
    import tempfile

    suffix = AUDIO_SUFFIXES.get(clip["media_type"], ".bin")
    try:
        data = base64.b64decode(clip["data"])
    except (ValueError, TypeError):
        return "not heard: its data isn't valid base64"
    with tempfile.TemporaryDirectory(prefix="quark-audio-") as folder:
        path = Path(folder) / f"clip{suffix}"
        path.write_bytes(data)
        try:
            transcript = voice.transcribe(path)
        except Exception as exc:  # noqa: BLE001 - VoiceError and decoding failures alike
            return f"not heard: {exc}"
    if not transcript.text:
        return "transcript: (no speech heard)"
    return f"transcript ({transcript.engine}): {transcript.text}"

CANCELLED_TEXT = "[stopped by the user]"
WAITING_TEXT = (
    "Quark is already answering in this conversation in another window (the terminal, the web "
    "or Telegram); this message goes as soon as that reply ends."
)
TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "length"})

def _mostly_reasoning(result) -> bool:
    """A reply cut off at the output limit that spent (nearly) all of it on reasoning: no text,
    or a few words of text against thousands of output tokens."""
    text = (result.content or "").strip()
    if not text:
        return True
    usage = getattr(result, "usage", None) or {}
    output = int(usage.get("output") or 0)
    # About 4 characters per token: the visible text is under a tenth of what was generated.
    return output > 0 and len(text) / 4 < output * 0.1


# Called before (output=None) and after each tool call runs.
OnTool = Callable[[str, dict, "str | None"], None]


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: ToolRegistry,
        session: Session,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        compact_threshold: int = DEFAULT_COMPACT_THRESHOLD,
        mode: str = "build",
        context_loader: Callable[[], str | None] | None = None,
        max_tool_iterations: int = MAX_TOOL_ITERATIONS,
        user_commands: dict[str, "UserCommand"] | None = None,
        checkpoints: "CheckpointStore | None" = None,
    ):
        self.provider = provider
        self.tools = tools
        self.session = session
        self.system_prompt = system_prompt
        self.compact_threshold = compact_threshold
        self.mode = mode
        self.max_tool_iterations = max_tool_iterations
        # Set by quark web for a turn nobody watches (a scheduled task, a webhook): Momentum's own
        # step limit is then capped at max_tool_iterations too (see _start_momentum).
        self.unattended = False
        self.context_loader = context_loader
        # Markdown slash commands discovered from .claude/commands, .cursor/commands,
        # .agents/commands or ~/.quark/commands; see user_commands.py. Keyed by name,
        # without the leading '/'.
        self.user_commands = user_commands or {}
        # Snapshots of the workspace's files before each response that could change them,
        # so /rewind and /undo can restore them; None turns that off (side agents, tests).
        self.checkpoints = checkpoints
        self._checkpoint_warned = False
        self.running_mode: str | None = None
        # Momentum mode (momentum.py): its limits, resolved on first use unless a front end set
        # them, the session's goal, and the bookkeeping of the turn running in it.
        self.momentum_limits: "momentum.Limits | None" = None
        self._goal_tool: "momentum.GoalTool | None" = None
        self._momentum: "momentum.Run | None" = None
        self.running_untrusted = False  # this turn carries outside data (see step())
        # Messages for the user (not the model), e.g. a context window mismatch; see pop_notices().
        self.notices: list[str] = []
        # Set by a front end to show a notice the moment it happens instead of after the turn.
        self.on_notice: Callable[[str], None] | None = None
        self._overthinking_noticed = False
        self._checked_server_context = False
        # Tokens the provider reported for the last request, and how many messages it covered.
        self._reported_tokens: int | None = None
        self._reported_len = 0
        # The window the compaction threshold was derived from, when known (see /context).
        self.context_window: int | None = None
        # The worker/expert pair when two models share the work (see routing.py and attach_duo()).
        self.duo: "Duo | None" = None
        # Named providers (routing.Profiles) for /provider and the duo; built on first use.
        self.profiles = None
        self.mcp = None  # the McpManager build_agent started, for /mcp
        self.mcp_mode = "off"
        self.workspace = None  # the project folder, set by build_agent (/export writes there)
        self._role: str | None = None
        self._on_reasoning: OnDelta | None = None
        self._turn_edits: list[tuple[str, dict]] = []
        self._turn_first_checkpoint: str | None = None
        self._handover: str | None = None
        # Commands from the hooks setting (see hooks.py); None: those of the agent that
        # started this one, if any (a side agent runs its parent's hooks).
        self.hooks: Hooks | None = None
        self._hook_stop: str | None = None

    def toggle_mode(self) -> str:
        """Build → Plan → Momentum → Build (Tab in the terminal, Shift+Tab in the web)."""
        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)] if self.mode in MODES else "build"
        return self.mode

    def full_system_prompt(self) -> str:
        """The system prompt plus the project guide, reread so edits (or /init) apply at once."""
        prompt = self.system_prompt + self._model_line() + self._workspace_line()
        roots = list(self.tools.read_roots)
        if roots:
            listing = "\n".join(f"- {root}" for root in roots)
            prompt += (
                "\n\nRead-only directories outside the workspace (read_file, list_dir and "
                f"search_files only; use absolute paths):\n{listing}"
            )
        context = self.context_loader() if self.context_loader else None
        if context:
            prompt += f"\n\nProject context:\n{context}"
        return prompt

    def _restore_tools(self) -> None:
        """With --progressive-tools, a new process starts with every topic locked: unlock again
        the ones this conversation already used, so reopening it (or answering from another
        front end) doesn't take tools away from the model mid-conversation."""
        index = getattr(self.tools, "tool_index", None)
        if index is not None:
            try:
                index.restore(self.session.messages)
            except Exception:  # noqa: BLE001 - a topic that fails to build stays locked, as before
                pass

    def _stale_tools_note(self) -> str:
        """When earlier results in this conversation said a tool was unknown or locked, the
        model tends to believe it for good ("I have no shell"). Tell it what it has now."""
        stale = ("Error: unknown tool '", "Unknown topic '")
        if not any(
            m.role == "tool" and (m.content.startswith(stale) or "\nUnknown topic '" in m.content)
            for m in self.session.messages
        ):
            return ""
        names = sorted(spec.name for spec in self.tools.specs())
        index = getattr(self.tools, "tool_index", None)
        locked = list(getattr(index, "_topics", {}) or {}) if index is not None else []
        note = (
            "\n\nTools you have right now: " + ", ".join(names) + "."
            + (f" More unlock with request_tools: {', '.join(locked)}." if locked else "")
            + " Earlier messages in this conversation may say a tool was unknown, locked or "
            "unavailable: that was a temporary problem and no longer holds. Go by this list, "
            "and call the tool when the user asks for something it does."
        )
        return note

    def _messages_for_model(self, specs) -> list[Message]:
        """The history as sent to the model: old "unknown tool" failures for tools it has now
        are replaced, and a note goes with the user's message (see quark/stale_tools.py).
        The conversation file keeps what really happened."""
        from .stale_tools import repair_history

        index = getattr(self.tools, "tool_index", None)
        topics = dict(getattr(index, "unlocked", {}) or {}) if index is not None else {}
        try:
            return repair_history(self.session.messages, {spec.name for spec in specs}, topics)
        except Exception:  # noqa: BLE001 - never lose a turn over this repair
            return self.session.messages

    def _workspace_line(self) -> str:
        """The folder the tools work in, as a full path, and the system it is on. Without it a
        model asked "where is the file?" answers with a path it guesses or recalls from another
        project (it once told a user C:\\ia\\... for a file it had written under WSL)."""
        folder = self._hook_cwd() or self.workspace
        if not folder:
            return ""
        return "\n\n" + workspace_description(Path(folder))

    def _model_line(self) -> str:
        """Which provider and model are answering, read on every request so a /model switch
        shows up in the next turn. Lets the model answer "which model are you?" directly
        instead of hunting through config files for it."""
        model = getattr(self.provider, "model", "") or ""
        if not model:
            return ""
        name = getattr(self.provider, "name", "") or ""
        where = f" via the {name} provider" if name else ""
        line = (
            f"\n\nYou are running on the model {model}{where}. If the user asks which model "
            "you are, say so directly without using tools."
        )
        if self.duo_active() and self._role:
            from .routing import ESCALATE_TOOL, EXPERT

            if self._role == EXPERT:
                line += (
                    " You are the expert in a pair of models: a smaller worker model does the "
                    "routine work in this conversation and hands you the hard parts. Earlier "
                    "steps may be the worker's; check them rather than trusting them."
                )
                if self._handover:
                    line += f" {self._handover}"
            else:
                line += (
                    " You are the worker in a pair of models: do the routine work yourself, and "
                    f"call {ESCALATE_TOOL} to hand the turn to a stronger expert model when the "
                    "task is beyond you."
                )
            try:
                line += self.duo.roster()
            except Exception:  # noqa: BLE001 - a profile that can't be built shouldn't stop the turn
                pass
        return line

    def overhead_tokens(self) -> int:
        """System prompt plus tool schemas, sent with every request."""
        specs = json.dumps([[s.name, s.description, s.parameters] for s in self.tools.specs()])
        return (len(self.full_system_prompt()) + len(specs)) // CHARS_PER_TOKEN

    def context_tokens(self) -> int:
        """Provider-reported usage for the last request plus an estimate for what was added since."""
        messages = self.session.messages
        if self._reported_tokens is not None and len(messages) >= self._reported_len:
            return self._reported_tokens + estimate_tokens(messages[self._reported_len :])
        return estimate_tokens(messages) + self.overhead_tokens()

    def context_is_estimated(self) -> bool:
        return self._reported_tokens is None or len(self.session.messages) < self._reported_len

    def context_fraction(self) -> float | None:
        """context_tokens() as a fraction of compact_threshold, or None when
        compaction (and so a known budget) is disabled."""
        if self.compact_threshold <= 0:
            return None
        return self.context_tokens() / self.compact_threshold

    def session_cost(self) -> float | None:
        """Estimated total dollar cost of this session's recorded usage so far, or
        None if no model in it has a known price (see quark.pricing)."""
        return session_usage_cost(self.session.usage)

    def _notify(self, text: str) -> None:
        """A notice worth seeing while the turn is still running."""
        if self.on_notice is not None:
            self.on_notice(text)
        else:
            self.notices.append(text)

    def _overthinking_notice(self) -> None:
        """Once per agent: say that the model thought through its whole output budget and how to
        make that rarer. Quark already recovers (it asks the model to act), but each such reply
        costs a full budget of output tokens and minutes of waiting."""
        if self._overthinking_noticed:
            return
        self._overthinking_noticed = True
        # Measured with glm-5.3-flash (bench/README.md): a lower --effort stopped the cut-offs but
        # solved no more and took more steps, so only a larger output limit is suggested.
        self._notify(
            "The model spent a whole reply thinking, up to the output limit, without acting; Quark asked it "
            "to act. If this happens often, raise the output limit (--max-tokens): with a thinking model, "
            "writing a whole new file can take 50,000 tokens or more."
        )

    def pop_notices(self) -> list[str]:
        notices, self.notices = self.notices, []
        return notices

    def _check_server_context(self) -> None:
        """Once per model: if the server runs it with less context than Quark plans to use,
        compact earlier and tell the user, instead of letting the server silently drop history."""
        if self._checked_server_context:
            return
        self._checked_server_context = True
        window = getattr(self.provider, "server_context_window", lambda: None)()
        if not window:
            return
        if self.compact_threshold <= 0:
            return  # explicitly disabled (--compact-threshold 0); leave it alone
        threshold = threshold_for_window(window)
        if threshold < self.compact_threshold:
            self.compact_threshold = threshold
            self.notices.append(
                f"The server runs {self.provider.model} with a {window:,}-token context, so Quark now "
                f"compacts history at ~{threshold:,} tokens. For more room, start Ollama with "
                "OLLAMA_CONTEXT_LENGTH=32768 (or larger) if your memory allows."
            )

    def has_images(self) -> bool:
        return any(m.images for m in self.session.messages)

    def invalidate_usage(self) -> None:
        self._reported_tokens = None

    @staticmethod
    def _note_repeat(tool_call, output: str, seen_results: dict[str, int]) -> "tuple[str, str | None] | None":
        """Counts identical (call, result) pairs since the workspace last changed. Returns the
        output to record and a stop reason once the limit is reached, or None for a first call."""
        key = json.dumps([tool_call.name, tool_call.arguments, output], sort_keys=True)
        seen_results[key] = seen_results.get(key, 0) + 1
        count = seen_results[key]
        if count == 1:
            return None
        limit = MAX_IDENTICAL_SHELL_RESULTS if tool_call.name == "run_shell" else MAX_IDENTICAL_RESULTS
        if count >= limit:
            return output, (
                f"Stopped: {tool_call.name} was called {count} times "
                "with the same arguments and got the same result."
            )
        if tool_call.name == "run_shell":
            note = f"[same output as the previous {count - 1} identical run(s) of this command]"
        else:
            note = "[repeated: this exact call already returned this result; use it instead of calling again]"
        if count == limit - 1:
            note += " [one more identical call with the same result ends the turn]"
        return f"{output}\n{note}", None

    def _max_calls(self, calls: list) -> int:
        """Tool calls allowed in one response: more when they are all side agents and more
        than the usual cap may run at once (--max-agents)."""
        tool = self.tools.get("spawn_agent")
        if tool is not None and calls and all(tc.name == "spawn_agent" for tc in calls):
            return max(MAX_TOOL_CALLS_PER_RESPONSE, int(getattr(tool, "max_parallel", 0) or 0))
        return MAX_TOOL_CALLS_PER_RESPONSE

    def _run_side_agents_in_parallel(self, calls: list, on_tool: "OnTool | None") -> dict[str, str]:
        """When a response asks for two or more side agents (and nothing else that could
        change files in between), runs them at the same time instead of one after another:
        each works in its own isolated copy, and their merges back are serialized by the tool.
        Returns their outputs by tool call id; empty when there's nothing to run in parallel."""
        spawns = [tc for tc in calls if tc.name == "spawn_agent" and tc.invalid_arguments is None]
        if any(tc.name != "spawn_agent" and tc.name not in NO_CHECKPOINT_TOOLS for tc in calls):
            return {}  # Another call could change files; keep the order the model gave.
        tool = self.tools.get("spawn_agent")
        if len(spawns) < 2 or tool is None or not getattr(tool, "parallel_safe", False):
            return {}
        jobs = []
        for tool_call in spawns:
            if on_tool:
                on_tool(tool_call.name, tool_call.arguments, None)
            intercepted = self._pre_tool(tool_call)
            fire_hook(self.tools.plugins, "on_tool_call", tool_call.name, tool_call.arguments)
            jobs.append((tool_call, intercepted))

        def run(job) -> str:
            tool_call, intercepted = job
            if intercepted.get("block"):
                return f"Error: {intercepted['reason']}"
            output = head_and_tail(self._execute(tool_call.name, intercepted), MAX_TOOL_OUTPUT_CHARS)
            return self._post_tool(tool_call, intercepted["arguments"], output)

        limit_of = getattr(tool, "parallel_limit", None)
        workers, note = limit_of(len(jobs)) if callable(limit_of) else (min(len(jobs), MAX_PARALLEL_SIDE_AGENTS), None)
        if note:
            self._notify(note)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            # Each thread gets a copy of this one's context, so the turn's cancel flag reaches it.
            futures = [pool.submit(contextvars.copy_context().run, run, job) for job in jobs]
            return {job[0].id: future.result() for job, future in zip(jobs, futures)}

    def _tool_images(self, output: str) -> tuple[list[dict], str]:
        """Images a tool returned (MCP), to attach to its result, and a note for the
        text when the current model can't take them."""
        images = output_images(output)
        if not images or getattr(self.provider, "supports_images", True) is not False:
            return images, ""
        return [], f"\n[{len(images)} image(s) not shown: {self.provider.model} doesn't accept images]"

    def _tool_audio(self, output: str) -> tuple[list[dict], str]:
        """Audio a tool returned (MCP): attached for a model that hears it; otherwise turned
        into text with the voice-note engine when one is set up, or a note saying it wasn't heard."""
        clips = output_audio(output)
        if not clips:
            return [], ""
        if getattr(self.provider, "supports_audio", False) and all(
            clip["media_type"] in HEARD_AUDIO_TYPES for clip in clips
        ):
            return clips, ""
        from . import voice

        if not voice.ready():
            return [], (
                f"\n[{len(clips)} audio clip(s) not heard: {self.provider.model} doesn't take audio, and "
                "no speech-to-text is set up for a transcript (`quark voice setup`)]"
            )
        lines = []
        for number, clip in enumerate(clips, start=1):
            lines.append(f"[audio {number}, {_transcript_of(clip, voice)}]")
        return [], "\n" + "\n".join(lines)

    # -- worker / expert ------------------------------------------------------------------

    def attach_duo(self, duo: "Duo | None") -> None:
        """Puts a worker/expert pair in charge of this agent's turns (None to stop)."""
        from .routing import ESCALATE_TOOL, AskExpertTool

        self.duo = duo
        if duo is None:
            self.tools.unregister(ESCALATE_TOOL)
            return
        if self.tools.get(ESCALATE_TOOL) is None:
            self.tools.register(AskExpertTool())
        if duo.enabled:
            self.provider = duo.worker
            self.invalidate_usage()

    def duo_active(self) -> bool:
        return self.duo is not None and self.duo.enabled

    def _use_role(self, role: str) -> None:
        self._role = role
        self.provider.on_reasoning = None
        self.provider = self.duo.provider(role)
        self.provider.on_reasoning = self._on_reasoning

    def _worker_active(self) -> bool:
        return self.duo_active() and self._role == "worker"

    def _can_escalate(self) -> bool:
        """Whether a failure or a stuck worker hands the turn to the expert."""
        return self._worker_active() and self.duo.escalate_on_failure

    def _expert_requested(self, peek: bool = False) -> str | None:
        from .routing import ESCALATE_TOOL

        tool = self.tools.get(ESCALATE_TOOL)
        reason = getattr(tool, "requested", None)
        if reason and not peek:
            tool.requested = None
        return reason

    def _escalate(self, reason: str) -> None:
        """The expert takes over the rest of this turn, with the whole conversation so far."""
        worker_model = self.provider.model
        worker_url = getattr(self.provider, "base_url", None)
        from .routing import hide_addresses

        self._use_role("expert")
        self.duo.stats["escalations"] += 1
        self.invalidate_usage()
        # Told to the expert in its system prompt (rebuilt on the switch), not written into the
        # conversation, so the user's messages stay as they wrote them.
        self._handover = (
            f"This turn started on the worker model {worker_model}; you took over because "
            f"{hide_addresses(reason, worker_url)}. That was the worker's problem, not yours and not "
            "the user's: don't mention it, just carry on with the user's request."
        )
        self._notify(f"Expert {self.provider.model} took over from {worker_model}: {reason}.")

    def _turn_diff(self) -> str:
        """What this turn changed in the workspace, as a unified diff when checkpoints are on,
        otherwise rebuilt from the edit tools' arguments."""
        store = self.checkpoints
        if store is not None and store.enabled and self._turn_first_checkpoint:
            try:
                after = store.snapshot("after turn")
                diff = store.diff(self._turn_first_checkpoint, after)
                if diff.strip():
                    return diff
            except Exception:  # noqa: BLE001 - fall back to the tool calls
                pass
        parts = []
        for name, arguments in self._turn_edits:
            path = arguments.get("path", "")
            if name == "write_file":
                parts.append(f"=== write_file {path}\n{arguments.get('content', '')}")
            elif name == "edit_file":
                edits = arguments.get("edits") or [arguments]
                for edit in edits:
                    parts.append(
                        f"=== edit_file {path}\n--- old\n{edit.get('old_text', '')}\n+++ new\n{edit.get('new_text', '')}"
                    )
            else:
                parts.append(f"=== {name} {json.dumps(arguments, ensure_ascii=False)[:2000]}")
        return "\n".join(parts)

    def _review(self, request: str, result: str, on_delta, on_tool, cancel) -> str:
        """When the worker finished a turn that changed files, the expert reviews the change;
        if it asks for fixes, the worker gets `review_fixes` rounds to make them."""
        from .routing import MAX_REVIEW_DIFF, REVIEW_SYSTEM, parse_review

        duo = self.duo
        fixes_left = duo.review_fixes
        while (
            duo.review == "edits"
            and self._role == "worker"
            and self._turn_edits
            and not (cancel is not None and cancel.is_set())
        ):
            diff = self._turn_diff()
            if len(diff) > MAX_REVIEW_DIFF:
                diff = diff[:MAX_REVIEW_DIFF] + "\n[diff truncated]"
            expert = duo.expert
            prompt = (
                f"The user asked:\n{request}\n\nThe worker model ({self.provider.model}) made these "
                f"changes:\n```diff\n{diff}\n```\n\nIts final answer to the user:\n{result}"
            )
            try:
                reply = expert.complete(messages=[Message(role="user", content=prompt)], tools=[], system=REVIEW_SYSTEM)
            except Exception as exc:  # noqa: BLE001 - a failed review shouldn't lose the turn
                self.notices.append(f"The expert {expert.model} couldn't review the changes: {str(exc)[:200]}")
                return result
            duo.stats["reviews"] += 1
            usage = getattr(reply, "usage", None)
            if usage:
                self.session.record_usage(
                    f"{expert.name}/{expert.model}", usage["input"], usage["output"], usage.get("cache_read", 0)
                )
                self.session.save()
            approved, body = parse_review(reply.content)
            if approved:
                self.notices.append(f"Expert {expert.model} reviewed the changes: OK.")
                return result
            if fixes_left <= 0:
                self.notices.append(f"Expert {expert.model} reviewed the changes and found problems:\n{body}")
                return result
            fixes_left -= 1
            duo.stats["fix_rounds"] += 1
            self.notices.append(f"Expert {expert.model} asked for changes; {self.provider.model} is making them.")
            self._turn_edits = []
            feedback = (
                f"[Review of your changes by the expert model {expert.model}]\n{body}\n\n"
                "Fix these problems now, then say briefly what you changed."
            )
            if on_delta:
                on_delta("\n\n")
            result = self._step(feedback, on_delta, on_tool, cancel)
        return result

    def _complete(self, request: dict, on_chunk: OnDelta, cancel: threading.Event | None):
        """provider.complete(), stoppable at any moment: a local model can spend minutes reading
        a long prompt before its first word, and nothing arrives to notice Esc in the meantime.
        The request runs on its own thread; on Esc the turn ends at once and that thread is
        left to stop at its next byte (on_chunk raises Cancelled, which closes the stream)."""

        def call():
            return self.provider.complete(
                messages=request["messages"], tools=request["tools"], system=request["system"], on_delta=on_chunk
            )

        run_limits = self._momentum
        if cancel is None and run_limits is None:
            return call()
        done = threading.Event()
        outcome: dict = {}

        def run() -> None:
            try:
                outcome["result"] = call()
            except BaseException as exc:  # noqa: BLE001 - handed to the turn's own thread
                outcome["error"] = exc
            finally:
                done.set()

        # A copy of this context, so the turn's cancel flag (current_cancel) reaches the provider.
        threading.Thread(target=contextvars.copy_context().run, args=(run,), daemon=True).start()
        while not done.wait(0.1):
            if cancel is not None and cancel.is_set():
                raise Cancelled
            if run_limits is not None and run_limits.out_of_time():
                # A local model can spend many minutes on one reply (reading, or a runaway
                # answer): Momentum's time limit holds in the middle of a request too.
                raise momentum.OutOfTime
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    def _finish(self, text: str) -> str:
        # Ending on an assistant message keeps user/assistant alternation valid for the next turn.
        self.session.append(Message(role="assistant", content=text))
        self.session.save()
        return text

    # -- Momentum mode (see momentum.py) --------------------------------------------------

    def _compact_turn(self, budget: int) -> None:
        """Folds this turn's earlier steps into a summary when they no longer fit (compact.py
        compact_within_turn). A failed summary leaves the history as it was."""
        try:
            compacted = compact_within_turn(
                self.session.messages, self.provider, budget, keep_recent_tokens_for(budget)
            )
        except Exception:  # noqa: BLE001 - the turn goes on; trimming already did what it could
            return
        if compacted is self.session.messages:
            return
        self.session.messages = compacted
        self.invalidate_usage()
        self.session.save()
        self._notify("The context was full, so Quark summarized the earlier steps of this task and carries on.")

    def _start_momentum(self, user_input: str) -> "momentum.Run":
        if self.momentum_limits is None:
            try:
                self.momentum_limits = momentum.Limits.resolve()
            except (TypeError, ValueError) as exc:
                self.momentum_limits = momentum.Limits()
                self.notices.append(f'Ignoring "{momentum.MODE}" in ~/.quark/config.json: {exc}')
        proof = self.momentum_limits.proof
        tool = self.tools.get(momentum.TOOL)
        if not isinstance(tool, momentum.GoalTool) or tool.store.session is not self.session or tool.proof != proof:
            tool = momentum.GoalTool(momentum.GoalStore(self.session), proof=proof)
            self.tools.register(tool)
        tool.done = None
        self._goal_tool = tool
        root = Path(self.workspace) if self.workspace else None
        goal = tool.store.load()
        if goal is not None and goal.finished:
            goal = None  # that task is over: a new message starts a new goal
        if goal is None:
            # The requirements are the user's own sentences (and those of a spec file the request
            # names), split by Quark: the model's own criteria lumped rules together.
            goal = momentum.Goal(request=user_input[:500], requirements=momentum.request_requirements(user_input, root))
        else:
            goal.blocked = ""  # the user answered: carry on with the same requirements
            if len(user_input.split()) > 8:
                # More than "go on": what the follow-up asks for is part of the task too.
                for text in momentum.request_requirements(user_input, root):
                    if text not in goal.requirements:
                        goal.requirements.append(text)
        tool.store.save(goal)
        tool.request = user_input[:500]
        tool.root = root
        run = momentum.Run(tool.store, self.momentum_limits, self.session_cost, root)
        if self.unattended:
            # Nobody can press Stop: the unattended cap on all requests applies to Momentum as
            # to Build, progress or not, since Momentum's own step limit counts only idle steps.
            run.total_steps = min(self.momentum_limits.steps, self.max_tool_iterations)
        tool.turn = run
        return run

    def _momentum_system(self, system: str) -> str:
        """The mode's short instructions. They never change within a conversation, so the
        server's prompt cache keeps working; the goal itself is kept by _momentum_note()."""
        proof = self.momentum_limits is not None and self.momentum_limits.proof
        return f"{system}\n\n{momentum.PROOF_PROMPT if proof else momentum.PROMPT}"

    def _momentum_note(self) -> None:
        """Keep the current goal in front of the model. Each goal call already returns the
        checklist; when the model can't see the current one (a new turn on an old goal, Quark's
        own check changed it, compaction dropped it), the goal goes into the conversation as a
        note. It stays there: requests only ever grow at the end, which is what a server's
        prompt cache can reuse. (A note sent last and dropped from the next request made Ollama
        re-read everything after the first one: 55% cached against 89% in Build mode.)"""
        goal = self._goal_tool.store.load() if self._goal_tool else None
        if goal is None or not goal.audited or goal.finished:
            return
        summary = goal.summary()
        if any(summary in (m.content or "") for m in self.session.messages):
            return
        text = f"[{momentum.NAME}] {summary}"
        if goal.request:
            text += f"\nThe request these requirements come from: {goal.request}"
        self.session.append(Message(role="user", content=text))
        self.session.save()

    def _momentum_unfinished(self, run: "momentum.Run", on_tool, cancel) -> str | None:
        """The model wants to end the turn. Returns what to tell it if the work isn't done
        (a requirement without proof, a failing check), or None to let the turn end."""
        store = run.store
        goal = store.load()
        if goal is None:
            return None
        last = self.session.messages[-1] if self.session.messages else None
        if last is not None and last.role == "assistant" and not last.tool_calls and not (last.content or "").strip():
            # An empty reply is no answer and no "done" (seen: a run that read five files, then
            # replied with nothing, and the turn ended with the task untouched).
            if run.idle_nudges >= momentum.MAX_IDLE_NUDGES:
                run.stop_reason = "the model gave no answer"
                return None
            run.idle_nudges += 1
            return momentum.EMPTY_NUDGE
        if goal.blocked:
            if goal.refused or run.challenged_block:
                return None
            # Small models call a failed edit a blocker. Nothing was refused, so ask once whether
            # it really needs the user.
            run.challenged_block = True
            reason, goal.blocked = goal.blocked, ""
            store.save(goal)
            return (
                f"[{momentum.NAME}] You reported a blocker ({reason[:200]}), but nothing was refused. A failed "
                "tool call is not a blocker: read the file again and retry another way. Only if you need "
                f"information that only the user has, call {momentum.TOOL} with blocked again."
            )
        can_write = self.tools.get("write_file") is not None
        if not goal.changes and not run.changes and can_write and run.changed_on_disk():
            # The model changed files with run_shell (sed, a script, git apply): that counts.
            goal.changes += 1
            store.save(goal)
        if not goal.changes and not run.changes:
            if run.attempts and not run.nudged_for_criteria:
                # It tried to change files and nothing came of it (failed or cut-off calls): a
                # stop here is giving up, not an answer.
                run.nudged_for_criteria = True
                return (
                    f"[{momentum.NAME}] You tried to change files but nothing has changed yet (see the "
                    "errors). If the request asks for changes, make them now with small tool calls, "
                    "reading a file before editing it. If it is only a question, answer it."
                )
            if run.done_now and not run.nudged_no_change and can_write:
                # "Done" with nothing changed: asked once, since a task may truly need no change.
                run.nudged_no_change = True
                return momentum.NO_CHANGE_DONE
            # A question, an explanation, a review: nothing to prove.
            goal.finished = True
            store.save(goal)
            return None
        if not goal.check:
            detected = momentum.detect_check(run.root)
            if detected:
                goal.check, goal.check_auto, goal.check_result = detected, True, ""
        tool = self._goal_tool
        if tool is not None and not tool.proof:
            # Like Copilot's Autopilot: the model says when it's done. A stop without that (often
            # "shall I go on?") gets one push to decide; a second stop is taken as the end.
            if tool.done is None and not run.asked_done:
                run.asked_done = True
                store.save(goal)
                return momentum.DONE_NUDGE
            return self._momentum_check_gate(run, goal, on_tool, cancel)
        for number, proof in list(goal.proof.items()):
            # A command's pass is stale after a later change; a cited test may be gone.
            if tool is None or tool._validate(goal, number, proof):
                del goal.proof[number]
        missing = goal.unproven()
        if missing:
            first_audit = not goal.audited
            goal.audited = True
            store.save(goal)
            if first_audit:
                check = ""
                if goal.check:
                    whose = " (the project's test command, chosen by Quark: set check= to change it)" if goal.check_auto else ""
                    check = f"\nQuark then runs the check `{goal.check}`{whose}."
                return (
                    f"[{momentum.NAME}] Before you finish, prove each requirement of the request. For each "
                    "requirement (R1, R2…: Quark's numbers, not the request's own) give: a test in the project that exercises it (file::test_name; write it if "
                    "there is none), a command you ran that passed after your last change (run: command), "
                    f"or n/a: why it isn't behaviour. Call {momentum.TOOL} with proof={{\"R1\": \"...\", ...}}. "
                    f"One test proves at most {momentum.MAX_PER_TEST}. If a new test fails, fix the code."
                    f"{check}\n{goal.summary()}"
                )
            if run.idle_nudges >= momentum.MAX_IDLE_NUDGES:
                run.stop_reason = f"requirements {momentum.number_ranges(missing)} without proof"
                return None
            run.idle_nudges += 1
            return (
                f"[{momentum.NAME}] Not finished: requirements {momentum.number_ranges(missing)} have no "
                f"proof yet. Write the tests they need and give them with {momentum.TOOL} proof=..., "
                f"or n/a: why for a sentence that isn't behaviour.\n{goal.summary()}"
            )
        return self._momentum_check_gate(run, goal, on_tool, cancel)

    def _momentum_check_gate(self, run: "momentum.Run", goal: "momentum.Goal", on_tool, cancel) -> str | None:
        """The check must pass after the last change: None to end the turn, else what to tell the model."""
        store = run.store
        if goal.check and (goal.check_result != "passed" or run.dirty) and not (cancel is not None and cancel.is_set()):
            if goal.check_result == "failed" and not run.dirty:
                # Nothing changed since it failed: running it again would only fail again.
                if run.idle_nudges >= momentum.MAX_IDLE_NUDGES:
                    run.stop_reason = "the check still fails"
                    return None
                run.idle_nudges += 1
                return (
                    f"[{momentum.NAME}] The check `{goal.check}` failed and nothing has changed since. "
                    "Don't describe what you will do: make the fix now with a tool call."
                )
            if run.checks >= momentum.MAX_CHECKS:
                run.stop_reason = "the check still fails"
                return None
            run.checks += 1
            run.dirty = False  # from here on, a change means the check must run again
            store.save(goal)
            output = self._momentum_check(goal.check, on_tool)
            goal = store.load() or goal
            if output is None or momentum.refused(output):
                goal.check_result = "not run (no shell)" if output is None else "refused"
                goal.finished = True
                store.save(goal)
                return None
            passed = momentum.check_passed(output)
            goal.check_result = "passed" if passed else "failed"
            if passed:
                run.passed[goal.check] = run.changes
                goal.finished = True
                store.save(goal)
                return None
            store.save(goal)
            return (
                f"[{momentum.NAME}] Quark ran the check `{goal.check}` "
                f"and it failed:\n{head_and_tail(output, momentum.CHECK_OUTPUT_CHARS)}\n"
                "Find the cause and fix it (or correct the check if it is wrong), then finish."
            )
        goal.finished = True
        store.save(goal)
        return None

    def _momentum_check(self, command: str, on_tool) -> str | None:
        """Runs the goal's check through run_shell, so approvals, rules and the sandbox apply
        exactly as to the model's own commands. None when there's no shell to run it."""
        if self.tools.get("run_shell") is None:
            # With --progressive-tools the shell may only be locked, not off: unlock it as a
            # call from the model would, or the check is skipped and the goal ends unchecked.
            # The index never offers "shell" when shell mode is off.
            index = getattr(self.tools, "tool_index", None)
            if index is None or not index.prepare_call("run_shell"):
                return None
        arguments = {"command": command}
        if self._momentum is not None and self._momentum.already_refused(momentum.call_key("run_shell", arguments)):
            return momentum.ALREADY_REFUSED
        # The plugins' before_tool_call and the PreToolUse hooks see it too, as any run_shell
        # call: a hook that blocks or rewrites a command isn't skipped because Quark ran it.
        from .message import ToolCall

        call = ToolCall(id=f"momentum-check-{uuid.uuid4().hex[:8]}", name="run_shell", arguments=arguments)
        intercepted = self._pre_tool(call)
        if intercepted.get("block"):
            output = f"Error: {intercepted.get('reason') or 'blocked by a hook'}"
            if on_tool:
                on_tool("run_shell", arguments, None)
                on_tool("run_shell", arguments, output)
            if self._momentum is not None:
                self._momentum.note_refusal(momentum.call_key("run_shell", arguments))
            return output
        arguments = intercepted.get("arguments", arguments)
        if on_tool:
            on_tool("run_shell", arguments, None)
        output = head_and_tail(self._execute("run_shell", {**intercepted, "arguments": arguments}), MAX_TOOL_OUTPUT_CHARS)
        output = self._post_tool(call, arguments, output)
        if on_tool:
            on_tool("run_shell", arguments, redact_secrets(output))
        if momentum.refused(output) and self._momentum is not None:
            self._momentum.note_refusal(momentum.call_key("run_shell", arguments))
        return output

    def _momentum_report(self, result: str, on_delta: OnDelta | None = None) -> str:
        """Adds what Quark knows for sure (criteria met, the check, steps, time) under the answer."""
        run, self._momentum = self._momentum, None
        if run is None:
            return result
        line = run.report(run.stop_reason)
        last = self.session.messages[-1] if self.session.messages else None
        if last is not None and last.role == "assistant" and not last.tool_calls:
            last.content = f"{last.content.rstrip()}\n\n{line}".lstrip()
            self.session.save()
        if on_delta:
            on_delta(f"\n\n{line}")
        return f"{result.rstrip()}\n\n{line}".lstrip()

    def _checkpoint(self, calls: list) -> None:
        """Snapshots the workspace before a response's tool calls run, if any of them could
        change files, and records it on that response (the last message) for /rewind and /undo."""
        if self.checkpoints is None or not self.checkpoints.enabled:
            return
        if all(tc.name in NO_CHECKPOINT_TOOLS or tc.invalid_arguments is not None for tc in calls):
            return
        try:
            self.session.messages[-1].checkpoint = self.checkpoints.snapshot()
            self._turn_checkpointed = True
            if self._turn_first_checkpoint is None:
                self._turn_first_checkpoint = self.session.messages[-1].checkpoint
        except Exception as exc:  # noqa: BLE001 - never stop a turn for this
            if not self._checkpoint_warned:
                self._checkpoint_warned = True
                self.notices.append(f"File checkpoints are off for this workspace ({exc}); /rewind and /undo will only rewind the conversation.")

    def _checkpoint_after(self) -> None:
        """At the end of a turn that took a checkpoint, snapshots the result too, so a later
        /undo can tell the agent's changes apart from ones made afterwards by hand."""
        if not getattr(self, "_turn_checkpointed", False) or not self.session.messages:
            return
        try:
            self.session.messages[-1].checkpoint_after = self.checkpoints.snapshot("after turn")
            self.session.save()
        except Exception:  # noqa: BLE001 - without it, /undo just restores every changed file
            pass

    # -- configured hooks (hooks.py) ---------------------------------------------------------

    def active_hooks(self) -> Hooks | None:
        return self.hooks if self.hooks is not None else current_hooks.get()

    def _hook_cwd(self):
        """Where this agent's tools work: a side agent's own copy of the workspace, so a hook
        that formats `tool_input.path` formats the file the call just changed."""
        return getattr(self.tools.get("read_file"), "workspace", None)

    def _hook_notices(self, result) -> None:
        for text in result.notices:
            self._notify(text)

    def _pre_tool(self, tool_call) -> dict:
        """Plugins' before_tool_call, then the PreToolUse hooks. Returns {"arguments": dict,
        "permission": None | "allow" | "ask"}, or {"block": True, "reason": str} and, when a
        hook ends the turn, "stop": reason."""
        intercepted = run_before_tool_call_hooks(self.tools.plugins, tool_call.name, tool_call.arguments)
        hooks = self.active_hooks()
        if intercepted.get("block") or hooks is None:
            return intercepted
        result = hooks.pre_tool_use(
            tool_call.name, intercepted["arguments"], self.session, self.running_mode or self.mode, self._hook_cwd()
        )
        self._hook_notices(result)
        if result.stop:
            return {"block": True, "reason": f"stopped by a hook: {result.stop_reason}", "stop": result.stop_reason}
        if result.block:
            return {"block": True, "reason": f"blocked by a hook: {result.reason}"}
        arguments = result.updated_input if result.updated_input is not None else intercepted["arguments"]
        return {"arguments": arguments, "permission": result.permission, "reason": result.reason}

    def _momentum_permissions(self, run) -> None:
        """What Momentum runs without asking (sandboxed commands, side agents), set on the tools
        there are now. Called again after tools are restored or unlocked mid-turn, which would
        otherwise ask as in Build."""
        shell = self.tools.get("run_shell")
        if getattr(shell, "isolation_pinned", False):
            shell = None  # a side agent's shell keeps the limits of the turn that started it
        spawn = self.tools.get("spawn_agent")
        if spawn is not None and hasattr(spawn, "auto_approved"):
            limits = self.momentum_limits
            # Momentum starts side agents without asking, as Rubén chose: they get the turn's own
            # limits (see SpawnAgentTool), so never while edits ask, which a side agent's don't.
            spawn.auto_approved = bool(
                run is not None and limits is not None and limits.approve_agents
                and getattr(self.tools, "edit_mode", "auto") != "ask"
            )
        if shell is not None and hasattr(shell, "auto_isolated"):
            limits = self.momentum_limits
            shell.auto_isolated = bool(run is not None and limits is not None and limits.approve_sandboxed)
            shell.refused_log = run.refused_commands if run is not None else None
            if limits is not None:
                shell.isolated_network = limits.network
            can_isolate = getattr(shell, "can_isolate", None)
            if shell.auto_isolated and not getattr(self, "_told_no_sandbox", False) and callable(can_isolate) and not can_isolate():
                # Said once, at the start: otherwise every command failing looks like a fault.
                self._told_no_sandbox = True
                self._notify(
                    f"{momentum.NAME}: this computer has no sandbox (`quark sandbox status`), so the "
                    "commands that would ask you are refused in this mode. Install bubblewrap (Linux, "
                    "WSL), run `quark sandbox setup` (Windows), or use Build mode to approve them yourself."
                )

    def _execute(self, name: str, intercepted: dict) -> str:
        """Runs the call. A hook's "allow" skips the tool's own approval; its "ask" asks the
        user even when the tool wouldn't."""
        if getattr(self, "_momentum", None) is not None:
            self._momentum_permissions(self._momentum)
        permission = intercepted.get("permission")
        tool = self.tools.get(name)
        if permission not in ("allow", "ask") or tool is None:
            return self.tools.execute(name, intercepted["arguments"])
        if permission == "ask":
            refused = self.tools.refused_by_rule(name, intercepted["arguments"])
            if refused:
                return refused
            hooks = self.active_hooks()
            approver = hooks.approver if hooks is not None else None
            reason = intercepted.get("reason") or ""
            detail = f"{name} {json.dumps(intercepted['arguments'], ensure_ascii=False)[:2000]}" + (f"\n({reason})" if reason else "")
            if approver is None or not approver(detail):
                return "Error: a hook asked for the user's approval and it wasn't given, so this was not run"
        if not hasattr(tool, "confirm"):
            return self.tools.execute(name, intercepted["arguments"])
        from .tools.approval import approve_all

        had_own = "confirm" in vars(tool)
        saved = tool.confirm
        tool.confirm = approve_all
        try:
            return self.tools.execute(name, intercepted["arguments"])
        finally:
            if had_own:
                tool.confirm = saved
            else:
                del tool.confirm

    def _post_tool(self, tool_call, arguments: dict, output: str) -> str:
        """PostToolUse hooks: what they say back is added to the result the model sees."""
        hooks = self.active_hooks()
        if hooks is None:
            return output
        result = hooks.post_tool_use(
            tool_call.name, arguments, output, self.session, self.running_mode or self.mode, self._hook_cwd()
        )
        self._hook_notices(result)
        extra = list(result.context)
        if result.block and result.reason:
            extra.insert(0, result.reason)
        if result.stop:
            self._hook_stop = result.stop_reason
        if not extra:
            return output
        return output + "\n\n[hook] " + "\n[hook] ".join(extra)

    def step(
        self,
        user_input: str,
        on_delta: OnDelta | None = None,
        on_tool: OnTool | None = None,
        cancel: threading.Event | None = None,
        on_reasoning: OnDelta | None = None,
        mode: str | None = None,
        untrusted: bool = False,
    ) -> str:
        """Runs one user turn. `mode` overrides the current mode for this turn only, so a queued
        message keeps the mode it was sent in. Another Quark answering in the same session
        (the TUI, the web, Telegram) is waited for first, so neither overwrites the other.
        `untrusted`: the message carries what someone else wrote (a webhook's request), so this
        turn can't change the memory, which every later session reads as the user's own facts."""
        self.running_untrusted = bool(untrusted)
        try:
            turn = getattr(self.session, "turn", None)
            if turn is None:
                return self._turn(user_input, on_delta, on_tool, cancel, on_reasoning, mode)
            with turn(waiting=lambda: self._notify(WAITING_TEXT), cancel=cancel) as ready:
                if not ready:
                    return CANCELLED_TEXT
                return self._turn(user_input, on_delta, on_tool, cancel, on_reasoning, mode)
        finally:
            self.running_untrusted = False

    def _turn(self, user_input, on_delta, on_tool, cancel, on_reasoning, mode) -> str:
        # Reload messages added to the on-disk session by other Quark instances
        # (e.g. the Telegram bridge) so self.session.save() doesn't overwrite them.
        self.session.load()
        hooks = self.active_hooks()
        hooks_token = current_hooks.set(hooks)
        try:
            # UserPromptSubmit and Stop are about the user's own messages: a side agent's task
            # (it inherits the hooks, self.hooks is None) only gets the tool hooks.
            if self.hooks is not None:
                submitted = hooks.user_prompt_submit(user_input, self.session, mode or self.mode)
                self._hook_notices(submitted)
                if submitted.block or submitted.stop:
                    # The message isn't sent; the reason is for the user, not the model.
                    return f"A hook stopped this message: {submitted.reason or submitted.stop_reason}"
                if submitted.context:
                    user_input = f"{user_input}\n\n" + "\n".join(f"<hook_context>\n{c}\n</hook_context>" for c in submitted.context)
            return self._turn_with_hooks(user_input, on_delta, on_tool, cancel, on_reasoning, mode)
        finally:
            current_hooks.reset(hooks_token)

    def _turn_with_hooks(self, user_input, on_delta, on_tool, cancel, on_reasoning, mode) -> str:
        from .team import run_team, team_task

        task = team_task(user_input)
        flow = None
        if task is None and self.hooks is not None and not user_input.lstrip().startswith("/"):
            from .flows import active_flow

            flow = active_flow()
        if flow is not None:
            # A flow chosen in Settings › Models: its steps run the turn (see flows.py).
            from .flows import run_flow

            token = current_cancel.set(cancel)
            self.running_mode = mode or self.mode
            self._turn_checkpointed = False
            try:
                result = run_flow(self, user_input.strip(), flow[0], flow[1], on_delta, on_tool, cancel)
                self._checkpoint_after()
                return result
            finally:
                current_cancel.reset(token)
                self.running_mode = None
        if task is not None:
            # /equipo TASK: the team of named subagents runs the turn (see team.py).
            token = current_cancel.set(cancel)
            self.running_mode = mode or self.mode
            self._turn_checkpointed = False
            try:
                result = run_team(self, user_input.strip(), task, on_delta, on_tool, cancel)
                self._checkpoint_after()
                return result
            finally:
                current_cancel.reset(token)
                self.running_mode = None
        token = current_cancel.set(cancel)
        self._on_reasoning = on_reasoning
        self.running_mode = mode or self.mode
        self._turn_edits = []
        self._turn_first_checkpoint = None
        self._handover = None
        route = None
        if self.duo_active():
            route = self.duo.choose(user_input, self.running_mode)
            user_input = route.text
            # With an expert ready to take over, don't wait long for a worker that's off.
            self.duo.expert.fail_fast = False
            self.duo.worker.fail_fast = self.duo.escalate_on_failure and self.duo.worker is not self.duo.expert
            # /worker forced onto a worker that failed recently: one second to see if it's back.
            self.duo.worker.probe = route.role == "worker" and self.duo.worker_is_down()
            self._use_role(route.role)
        else:
            self._role = None
            self.provider.fail_fast = False
            head, _, rest = user_input.lstrip().partition(" ")
            if head.lower() in ("/expert", "/worker") and rest.strip():
                # Without a duo there's one model: send the message itself.
                user_input = rest.strip()
                self.notices.append(f"The duo is off, so {self.provider.model} answered ({head} needs /duo on).")
        self.provider.on_reasoning = on_reasoning
        fire_hook(self.tools.plugins, "on_turn_start", self.session)
        self._turn_checkpointed = False
        try:
            result = self._step(user_input, on_delta, on_tool, cancel)
            if route is not None:
                self.duo.stats["expert_turns" if self._role == "expert" else "worker_turns"] += 1
                result = self._review(user_input, result, on_delta, on_tool, cancel)
            result = self._momentum_report(result, on_delta)
            self._checkpoint_after()
            fire_hook(self.tools.plugins, "on_turn_end", self.session, result)
            return result
        finally:
            self._momentum = None
            current_cancel.reset(token)
            self.provider.on_reasoning = None
            self._on_reasoning = None
            self.running_mode = None
            if self.duo_active():
                # Between turns the worker is the agent's model: /model, compaction and
                # summaries use it.
                self.provider = self.duo.worker
            self._role = None

    def _step(
        self,
        user_input: str,
        on_delta: OnDelta | None,
        on_tool: OnTool | None,
        cancel: threading.Event | None,
    ) -> str:
        # A huge QUARK.md shouldn't leave history with no room at all.
        budget = max(self.compact_threshold - self.overhead_tokens(), self.compact_threshold // 4)
        if self.compact_threshold > 0:
            compacted = maybe_compact(
                self.session.messages,
                self.provider,
                budget,
                keep_recent_tokens=keep_recent_tokens_for(budget),
            )
            if compacted is not self.session.messages:
                self.invalidate_usage()
            self.session.messages = compacted

        text, images = expand_with_images(
            user_input, self.tools, images_ok=getattr(self.provider, "supports_images", True)
        )
        self.session.append(Message(role="user", content=from_a_person(text), images=images))

        # Captured once so switching modes mid-turn only affects the next message.
        plan = (self.running_mode or self.mode) == "plan"
        run = self._momentum = self._start_momentum(user_input) if (self.running_mode or self.mode) == momentum.MODE else None
        self._momentum_permissions(run)
        self._restore_tools()
        # Tools restored just now, or unlocked later with request_tools (agent.step's progressive
        # mode), get the same Momentum permissions: see _execute.
        self._momentum_permissions(run)
        system = self.full_system_prompt() + self._stale_tools_note()
        if plan:
            system = f"{system}\n\n{PLAN_PROMPT}"

        invalid_rounds = 0
        seen_results: dict[str, int] = {}
        # The workspace's files after the last tool call: a shell command that changed them (sed,
        # a script, `git apply`) makes repeating an earlier call a fresh check, as an edit does.
        workspace_root = getattr(self, "workspace", None)
        files_seen = momentum.workspace_fingerprint(Path(workspace_root)) if workspace_root else None
        partial: list[str] = []
        stop_continuations = 0
        self._hook_stop = None
        role_seen = self._role

        def on_chunk(text: str) -> None:
            if (cancel is not None and cancel.is_set()) or (run is not None and run.expired):
                raise Cancelled
            partial.append(text)
            if on_delta:
                on_delta(text)

        iterations = 0
        # In Momentum mode its own limits (steps, minutes, cost) end the turn instead.
        limit = self.max_tool_iterations if run is None else float("inf")
        while True:
            if run is not None:
                reached = run.limit_reached()
                if reached:
                    run.stop_reason = reached
                    return self._finish(f"Stopped at {reached} before the work was finished.")
            if iterations >= limit:
                if not self._can_escalate():
                    return self._finish("Reached the maximum number of tool iterations without a final answer.")
                self._escalate("the worker ran out of steps without finishing")
                limit += max(4, self.max_tool_iterations // 2)
            iterations += 1
            if cancel is not None and cancel.is_set():
                return self._finish(CANCELLED_TEXT)
            if self._role != role_seen:
                # The expert took over: tell it which model it is now.
                role_seen = self._role
                system = self.full_system_prompt() + self._stale_tools_note() + (f"\n\n{PLAN_PROMPT}" if plan else "")
            if self.compact_threshold > 0:
                last_assistant = max(
                    i for i, m in enumerate(self.session.messages) if m.role != "tool"
                )
                keep_last = len(self.session.messages) - last_assistant
                # Semantic first: drop stale repeats of the same read_file/list_dir call
                # outright, before falling back to token-threshold head-and-tail trimming.
                collapsed = collapse_superseded_tool_outputs(self.session.messages, budget, keep_last)
                trimmed = trim_old_tool_outputs(collapsed, budget, keep_last)
                trimmed = trim_old_tool_arguments(trimmed, budget, keep_last)
                if trimmed is not self.session.messages and trimmed != self.session.messages:
                    self.invalidate_usage()
                self.session.messages = trimmed
                if iterations > 1 and estimate_tokens(self.session.messages) > budget:
                    # This turn alone outgrew the context (a long Momentum run): without this a
                    # local server drops the start of the conversation, request included.
                    self._compact_turn(budget)
            specs = self.tools.specs()
            if plan:
                specs = [spec for spec in specs if spec.name in READ_ONLY_TOOLS]
            if run is None:
                specs = [spec for spec in specs if spec.name != momentum.TOOL]
            if self.running_untrusted:
                specs = [spec for spec in specs if spec.name not in MEMORY_TOOLS]
            partial.clear()
            request_system = system if run is None else self._momentum_system(system)
            if not self._worker_active():
                from .routing import ESCALATE_TOOL

                specs = [spec for spec in specs if spec.name != ESCALATE_TOOL]
            if run is not None:
                self._momentum_note()
            model_messages = self._messages_for_model(specs)
            request = run_before_request_hooks(self.tools.plugins, model_messages, specs, request_system)
            try:
                result = self._complete(request, on_chunk, cancel)
            except momentum.OutOfTime:
                run.stop_reason = run.limit_reached() or "the time limit"
                return self._finish(f"Stopped at {run.stop_reason} in the middle of a reply, before the work was finished.")
            except Cancelled:
                return self._finish(f"{''.join(partial).rstrip()}\n{CANCELLED_TEXT}".lstrip())
            except Exception as exc:  # noqa: BLE001 - the expert can take over a failed worker
                if not self._can_escalate():
                    raise
                self.duo.worker_failed()
                self._escalate(f"the worker's request failed ({str(exc)[:200] or exc.__class__.__name__})")
                continue
            self.session.append(
                Message(role="assistant", content=result.content, tool_calls=result.tool_calls)
            )
            self._check_server_context()
            notice = getattr(self.provider, "notice", None)
            if notice:  # the ChatGPT plan's one-time "you're using your plan" notice
                self.provider.notice = ""
                self._notify(notice)
            if run is not None:
                run.steps += 1
                run.idle_steps += 1
            usage = getattr(result, "usage", None)
            if usage:
                self._reported_tokens = usage["input"] + usage["output"]
                self._reported_len = len(self.session.messages)
                self.session.record_usage(
                    f"{self.provider.name}/{self.provider.model}",
                    usage["input"],
                    usage["output"],
                    usage.get("cache_read", 0),
                )

            truncated = getattr(result, "stop_reason", None) in TRUNCATED_STOP_REASONS
            if not result.tool_calls:
                if truncated and _mostly_reasoning(result) and invalid_rounds < MAX_INVALID_ROUNDS:
                    # (Nearly) all of it went on reasoning, common with thinking models: rather
                    # than end the turn with nothing done, ask once more for an action. A line
                    # such as "Now I'll rewrite the parser." before the cut is no answer either.
                    invalid_rounds += 1
                    self._overthinking_notice()
                    self.session.messages[-1].content = f"{result.content.rstrip()}\n{TRUNCATED_TEXT}".lstrip()
                    self.session.append(Message(role="user", content=OVERTHINKING_NUDGE))
                    self.session.save()
                    continue
                if truncated:
                    self.session.messages[-1].content = f"{result.content.rstrip()}\n{TRUNCATED_TEXT}".lstrip()
                    self.session.save()
                    if run is None:
                        return self.session.messages[-1].content
                    # Momentum: a cut-off reply isn't the end of the task; its checks decide.
                    nudge = self._momentum_unfinished(run, on_tool, cancel)
                    if nudge:
                        self.session.append(Message(role="user", content=nudge))
                        self.session.save()
                        continue
                    return self.session.messages[-1].content
                self.session.save()
                hooks = self.hooks
                if hooks is not None and stop_continuations < MAX_STOP_CONTINUATIONS:
                    stopping = hooks.stop(stop_continuations > 0, result.content, self.session, self.running_mode or self.mode)
                    self._hook_notices(stopping)
                    if stopping.block and not stopping.stop:
                        # A Stop hook wants more work (e.g. the tests still fail): go on with its reason.
                        stop_continuations += 1
                        self.session.append(Message(role="user", content=f"[Stop hook] {stopping.reason}"))
                        self.session.save()
                        continue
                if run is not None:
                    nudge = self._momentum_unfinished(run, on_tool, cancel)
                    if nudge:
                        self.session.append(Message(role="user", content=nudge))
                        self.session.save()
                        continue
                return result.content

            calls = result.tool_calls
            if truncated:
                # The last call's arguments were cut off; running any of them could act on half a request.
                invalid_rounds += 1
                if run is not None:
                    run.attempts += 1
                for tool_call in calls:
                    self.session.append(
                        Message(
                            role="tool",
                            content=(
                                "Error: your reply hit the output token limit before this call was complete, "
                                "so no call in it was run. Send smaller calls (e.g. write a short file, then "
                                "add to it with edit_file)."
                            ),
                            tool_call_id=tool_call.id,
                            name=tool_call.name,
                        )
                    )
                self.session.save()
                if invalid_rounds > MAX_INVALID_ROUNDS:
                    return self._finish("Stopped: the model's replies kept hitting the output token limit.")
                continue
            too_many = len(calls) > self._max_calls(calls)
            if not too_many and not plan:
                self._checkpoint(calls)
            if too_many or any(tc.invalid_arguments is not None for tc in calls):
                invalid_rounds += 1
            stop_reason = None
            parallel = (
                {}
                if too_many or plan
                else self._run_side_agents_in_parallel(calls, on_tool)
            )

            for tool_call in calls:
                images: list[dict] = []
                audio: list[dict] = []
                if too_many:
                    output = (
                        f"Error: {len(calls)} tool calls in one response; at most "
                        f"{self._max_calls(calls)} are allowed, so none were run"
                    )
                elif tool_call.invalid_arguments is not None:
                    output = (
                        f"Error: the arguments for {tool_call.name} were not a valid JSON "
                        "object, so it was not run; send the call again with valid arguments"
                    )
                elif plan and tool_call.name not in READ_ONLY_TOOLS:
                    output = f"Error: {tool_call.name} is not available in Plan mode"
                elif run is not None and run.already_refused(momentum.call_key(tool_call.name, tool_call.arguments)):
                    output = momentum.ALREADY_REFUSED
                elif self.running_untrusted and tool_call.name in MEMORY_TOOLS:
                    output = (
                        f"Error: {tool_call.name} is not available while handling data from another "
                        "service (a webhook): the memory only changes on the user's own messages"
                    )
                elif tool_call.id in parallel:
                    # Already run, alongside the other side agents of this response.
                    output = parallel[tool_call.id]
                    redacted = redact_secrets(output)
                    if on_tool:
                        on_tool(tool_call.name, tool_call.arguments, redacted)
                    fire_hook(self.tools.plugins, "on_tool_result", tool_call.name, tool_call.arguments, redacted)
                    seen_results.clear()
                else:
                    if on_tool:
                        on_tool(tool_call.name, tool_call.arguments, None)
                    intercepted = self._pre_tool(tool_call)
                    fire_hook(self.tools.plugins, "on_tool_call", tool_call.name, tool_call.arguments)
                    if intercepted.get("block"):
                        output = f"Error: {intercepted['reason']}"
                        if intercepted.get("stop"):
                            self._hook_stop = intercepted["stop"]
                    else:
                        raw = self._execute(tool_call.name, intercepted)
                        images, note = self._tool_images(raw)
                        audio, heard = self._tool_audio(raw)
                        text = _unattached(str(raw), "image", len(output_images(raw)) if not images else 0)
                        text = _unattached(text, "audio", len(output_audio(raw)) if not audio else 0)
                        output = head_and_tail(text + note + heard, MAX_TOOL_OUTPUT_CHARS)
                        output = self._post_tool(tool_call, intercepted["arguments"], output)
                    redacted = redact_secrets(output)
                    if on_tool:
                        on_tool(tool_call.name, tool_call.arguments, redacted)
                    fire_hook(self.tools.plugins, "on_tool_result", tool_call.name, tool_call.arguments, redacted)
                    if run is not None:
                        run.after_tool(tool_call.name, tool_call.arguments, output, self._goal_tool)
                    shell_changed = False
                    if files_seen is not None and (tool_call.name == "run_shell" or tool_call.name in STATE_CHANGING_TOOLS):
                        files_now = momentum.workspace_fingerprint(Path(workspace_root))
                        shell_changed = tool_call.name == "run_shell" and files_now is not None and files_now != files_seen
                        files_seen = files_now
                    if shell_changed or (tool_call.name in STATE_CHANGING_TOOLS and not output.startswith("Error")):
                        # The workspace changed: repeating an earlier call now checks something new.
                        seen_results.clear()
                        if not shell_changed:
                            self._turn_edits.append((tool_call.name, dict(intercepted["arguments"])))
                    else:
                        repeat = self._note_repeat(tool_call, output, seen_results)
                        if repeat is not None:
                            output, reason = repeat
                            stop_reason = stop_reason or reason
                self.session.append(
                    Message(
                        role="tool",
                        content=output,
                        tool_call_id=tool_call.id,
                        name=tool_call.name,
                        images=images,
                        audio=audio,
                    )
                )

            # Saved every round, so a failure later in the turn doesn't lose the record of edits made.
            self.session.save()
            if self._hook_stop:
                return self._finish(f"Stopped by a hook: {self._hook_stop}")
            if invalid_rounds > MAX_INVALID_ROUNDS:
                stop_reason = "Stopped: the model kept sending invalid tool calls."
            asked = self._expert_requested()
            if asked and self._worker_active():
                self._escalate(f"the worker asked for it: {asked}")
                continue
            if stop_reason and self._can_escalate():
                self._escalate(f"the worker got stuck ({stop_reason.removeprefix('Stopped: ')})")
                invalid_rounds = 0
                seen_results.clear()
                continue
            tool = self._goal_tool
            if run is not None and tool is not None and tool.done is not None and not self._hook_stop:
                # The model said it's done: Quark checks the work, and if it holds, the model's own
                # words end the turn without another request.
                summary, tool.done = tool.done, None
                run.asked_done = True
                run.done_now = True
                try:
                    nudge = self._momentum_unfinished(run, on_tool, cancel)
                finally:
                    run.done_now = False
                if nudge:
                    self.session.append(Message(role="user", content=nudge))
                    self.session.save()
                    continue
                if on_delta:
                    on_delta(summary)
                return self._finish(summary)
            if run is not None and not self._hook_stop and invalid_rounds <= MAX_INVALID_ROUNDS:
                # A loop: one nudge to change approach, then stop. A run of steps with no change: one nudge.
                stuck = run.stuck(repeating=stop_reason is not None)
                if stuck == "idle":
                    if run.idle_steps > momentum.STALL_STEPS and self._can_escalate():
                        # The worker keeps probing without changing anything: the expert takes over.
                        self._escalate(f"the worker made no change in {run.idle_steps} steps")
                        continue
                    self.session.append(Message(role="user", content=run.idle_text()))
                    self.session.save()
                    continue
                if stuck == "nudge":
                    seen_results.clear()
                    stop_reason = None
                    self.session.append(Message(role="user", content=momentum.REASSESS))
                    self.session.save()
                    continue
                if stuck == "stop":
                    run.stop_reason = "no progress after a change of approach"
                    stop_reason = stop_reason or "Stopped: no progress in the last steps, even after changing approach."
            if stop_reason:
                return self._finish(stop_reason)
