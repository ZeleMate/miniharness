"""What happens when a run ends in a way nobody planned: errors, cut-offs, lost events."""

import io
import json
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from miniharness import Agent, Harness, LLMResponse, Message, PlannerAgent, ToolCall
from miniharness.adapters import AnthropicMessagesAdapter
from miniharness.errors import MalformedResponseError
from miniharness.events import (
    EventBus,
    ModelCalled,
    RunFailed,
    RunFinished,
    RunStarted,
    StateChanged,
    TokenStreamed,
    ToolCalled,
)
from miniharness.observers import ConsolePrinter, JsonlTracer
from miniharness.providers import MockProvider
from miniharness.team import Team
from miniharness.text import describe_error
from miniharness.tools import (
    PolicyChain,
    ReadFile,
    Toolbox,
    ToolboxView,
    WriteFile,
    can_rewind,
)
from miniharness.trace import CostSummary, HtmlReport, build_trace, load_trace
from miniharness.types import Usage


def tool(name, stop="tool_calls", raw=None, text="", **arguments):
    calls = [ToolCall(id=f"c-{name}", name=name, arguments=arguments)]
    return LLMResponse(
        Message("assistant", text, tool_calls=calls, raw=raw), stop, Usage(10, 5, 0.01)
    )


def say(text):
    return LLMResponse(Message("assistant", text), "end", Usage(10, 5, 0.01))


def recorded():
    bus, events = EventBus(), []
    bus.subscribe(events.append)
    return bus, events


def harness(script, **kwargs):
    return Harness(MockProvider(script), console=False, **kwargs)


# --- A step that raises (D250) -------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_a_failed_step_is_announced_and_raised(stream):
    bus, events = recorded()
    agent = Agent(MockProvider([ValueError("net down")]), events=bus, stream=stream)

    with pytest.raises(ValueError, match="net down"):
        agent.run("x")

    assert events[-1] == RunFailed("ValueError: net down", agent="agent", depth=0)
    assert not any(isinstance(e, RunFinished) for e in events)
    assert isinstance(agent.failure, ValueError)


def test_a_failed_agent_can_start_another_run():
    agent = Agent(MockProvider([ValueError("net down"), say("fine")]))
    with pytest.raises(ValueError, match="net down"):
        agent.run("first")

    assert agent.run("second") == "fine"
    assert agent.failure is None
    assert [m.content for m in agent.messages[1:]] == ["second", "fine"]


def test_a_failed_step_is_undone_before_it_is_retried():
    class Picky(Agent):
        def finish(self, response):
            if response.message.content == "bad":
                raise ValueError("not what I asked for")
            return super().finish(response)

    # One step allowed: a failed attempt doesn't use it up
    agent = Picky(MockProvider([say("bad"), say("good")]), max_steps=1)
    with pytest.raises(ValueError, match="not what"):
        agent.run("x")
    assert [m.role for m in agent.messages] == ["system", "user"]

    assert agent.run_to_end() == "good"
    assert [m.role for m in agent.messages] == ["system", "user", "assistant"]


@pytest.mark.parametrize("new_state", ["thinking", "acting_on_tools"])
def test_an_interrupted_observer_does_not_block_the_next_run(new_state):
    # Ctrl-C while a checkpoint is being written, right after the state changed
    script = [say("fine")]
    if new_state == "acting_on_tools":
        script.insert(0, tool("current_time"))
    agent, events = interrupted_on(
        lambda e: isinstance(e, StateChanged) and e.new == new_state, script
    )
    with pytest.raises(KeyboardInterrupt):
        agent.run("first")
    assert isinstance(events[-1], RunFailed)

    assert agent.run("second") == "fine"


def test_undoing_a_step_survives_a_hook_that_rewrites_the_conversation():
    class Remembering(Agent):
        def think(self, messages):
            messages.insert(1, Message("user", "memory"))
            return super().think(messages)

    agent = Remembering(MockProvider([ValueError("blip"), say("ok")]))
    with pytest.raises(ValueError, match="blip"):
        agent.run("task")

    assert [m.content for m in agent.messages[1:]] == ["task"]


def test_an_abandoned_step_does_not_use_up_a_step():
    agent = Agent(MockProvider([say("ok"), say("ok")]), max_steps=1, stream=True)
    run = agent.iter_run("x")
    while not isinstance(next(run), TokenStreamed):
        pass
    run.close()

    assert agent.run_to_end() == "ok"


def test_closing_an_old_iterator_late_changes_nothing():
    agent = Agent(MockProvider([say("ok"), say("final")]), stream=True)
    run = agent.iter_run("x")
    while not isinstance(next(run), TokenStreamed):
        pass
    agent.run_to_end()

    run.close()

    assert agent.answer == "final"
    assert agent.failure is None


@pytest.mark.parametrize(
    "event", [RunStarted, StateChanged, TokenStreamed, ModelCalled, ToolCalled]
)
def test_a_harness_works_again_after_leaving_a_stream_early(event):
    # No budget: what an abandoned call cost is unknown, so a budget would stop (D48)
    h = harness([tool("current_time", text="Hm"), *[say("two")] * 2], budget=None)
    for e in h.stream("a"):
        if isinstance(e, event):
            break

    h.run("b")
    assert h.agent.messages[1].content == "b"
    assert h.agent.done


def test_leaving_an_iterator_after_someone_else_moved_the_agent():
    agent = Agent(MockProvider([tool("current_time"), say("ok")]))
    run = agent.iter_run("x")
    next(run)
    agent.step()

    run.close()

    with pytest.raises(RuntimeError, match="already running"):
        agent.start("y")


def test_a_failed_resume_does_not_cost_the_conversation(tmp_path):
    blip = ValueError("blip")
    h = harness([say("one"), blip, blip, say("three")], checkpoint=tmp_path / "c.json")
    h.run("first")
    with pytest.raises(ValueError, match="blip"):
        h.follow_up("second")
    with pytest.raises(ValueError, match="blip"):
        h.resume()

    assert h.follow_up("third") == "three"
    said = [m.content for m in h.agent.messages[1:]]
    assert said == ["first", "one", "third", "three"]


def test_a_checkpoint_that_cannot_be_read_changes_nothing():
    agent = Agent(MockProvider([say("ok")]))
    agent.start("other")
    broken = replace(agent.checkpoint(), state={"name": "no such state"})
    agent.run_to_end()
    before = list(agent.messages)

    with pytest.raises(ValueError, match="no such state"):
        agent.restore(broken)

    assert (agent.answer, agent.messages) == ("ok", before)


def test_a_run_that_cannot_start_is_not_announced():
    class Broken(Agent):
        def first_state(self):
            raise ValueError("no state")

    bus, events = recorded()
    with pytest.raises(ValueError, match="no state"):
        Broken(MockProvider([]), events=bus).run("x")

    assert events == []


def test_a_run_that_cannot_start_does_not_hide_why_the_last_one_failed():
    class Picky(Agent):
        def initial_messages(self, task):
            if task == "bad":
                raise TypeError("bad task")
            return super().initial_messages(task)

    bus, events = recorded()
    agent = Picky(MockProvider([ValueError("net"), say("ok")]), events=bus)
    with pytest.raises(ValueError, match="net"):
        agent.run("one")
    with pytest.raises(TypeError, match="bad task"):
        agent.run("bad")

    assert [e.error for e in events if isinstance(e, RunFailed)] == ["ValueError: net"]
    assert isinstance(agent.failure, ValueError)
    assert agent.run_to_end() == "ok"  # still the first run


@pytest.mark.parametrize(
    ("message", "announced"),
    [
        ("401 for url 'https://h/v1?key=SECRET'", "401 for url 'https://h/v1?..."),
        (
            "too many retries with url: /v1?key=SECRET)",
            "too many retries with url: /v1?...",
        ),
        ("GET https://me:SECRET@h/v1 failed", "GET https://...@h/v1 failed"),
        ("Really? Yes: a=b and/or c", "Really? Yes: a=b and/or c"),
    ],
)
def test_an_error_is_announced_without_the_keys_in_its_url(message, announced):
    bus, events = recorded()
    h = harness([tool("helper", task="x"), ValueError(message), say("ok")], events=bus)
    h.add_helper("helper", "Helps.")
    h.run("x")

    [failure] = [e for e in events if isinstance(e, RunFailed)]
    [call] = [e for e in events if isinstance(e, ToolCalled)]
    assert failure.error == f"ValueError: {announced}"
    assert call.output == f"Error: ValueError: {announced}"


def test_a_failed_follow_up_can_be_replaced_by_another():
    h = harness([say("one"), tool("current_time"), ValueError("blip"), say("three")])
    h.run("first")
    with pytest.raises(ValueError, match="blip"):
        h.follow_up("second")

    assert h.follow_up("third") == "three"
    said = [m.content for m in h.agent.messages[1:]]
    assert said == ["first", "one", "third", "three"]


def test_a_failed_first_run_has_nothing_to_follow_up_on():
    h = harness([ValueError("blip")])
    with pytest.raises(ValueError, match="blip"):
        h.run("first")

    with pytest.raises(RuntimeError, match="Can only follow up"):
        h.follow_up("second")


def interrupted_on(match, script):
    """An agent whose observer is hit by Ctrl-C at the first event that matches."""
    armed = [True]

    def interrupt(event):
        if armed and match(event):
            armed.clear()
            raise KeyboardInterrupt

    bus, events = recorded()
    bus.subscribe(interrupt)
    return Agent(MockProvider(script), events=bus), events


def test_an_interrupted_follow_up_leaves_no_message_behind():
    agent, _ = interrupted_on(
        lambda e: isinstance(e, RunStarted) and e.task == "second",
        [say("one"), say("three")],
    )
    agent.run("first")
    with pytest.raises(KeyboardInterrupt):
        agent.follow_up("second")

    agent.follow_up("third")
    agent.run_to_end()

    said = [m.content for m in agent.messages[1:]]
    assert said == ["first", "one", "third", "three"]


def test_an_interrupted_start_leaves_a_failed_follow_up_as_it_was():
    agent, _ = interrupted_on(
        lambda e: isinstance(e, RunStarted) and e.task == "new",
        [say("one"), ValueError("blip"), say("three")],
    )
    agent.run("first")
    agent.follow_up("second")
    with pytest.raises(ValueError, match="blip"):
        agent.run_to_end()
    with pytest.raises(KeyboardInterrupt):
        agent.start("new")

    agent.follow_up("third")
    assert agent.run_to_end() == "three"


def test_an_interrupt_as_the_run_finishes_still_reports_the_finish():
    agent, events = interrupted_on(
        lambda e: isinstance(e, StateChanged) and e.new == "done", [say("ok")]
    )
    with pytest.raises(KeyboardInterrupt):
        agent.run("x")

    assert isinstance(events[-1], RunFinished)
    assert agent.answer == "ok"


def test_a_harness_works_again_after_max_steps():
    h = harness([tool("current_time"), say("fine")], max_steps=1)
    with pytest.raises(RuntimeError, match="did not finish"):
        h.run("first")

    assert h.run("second") == "fine"


def test_a_failed_step_can_be_retried_where_it_stopped():
    agent = Agent(MockProvider([tool("current_time"), ValueError("blip"), say("ok")]))
    with pytest.raises(ValueError, match="blip"):
        agent.run("x")

    assert agent.run_to_end() == "ok"
    assert [m.role for m in agent.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]


def test_an_interrupt_does_not_block_the_next_run():
    class Interrupted(MockProvider):
        def complete(self, messages, tools):
            if not self.calls:
                self.calls.append([])
                raise KeyboardInterrupt
            return super().complete(messages, tools)

    agent = Agent(Interrupted([say("fine")]))
    with pytest.raises(KeyboardInterrupt):
        agent.run("first")

    assert agent.run("second") == "fine"


def test_stepping_a_finished_agent_is_misuse_not_a_failed_run():
    bus, events = recorded()
    agent = Agent(MockProvider([say("ok")]), events=bus)
    agent.run("x")

    with pytest.raises(RuntimeError, match="done"):
        agent.step()

    assert agent.failure is None
    assert not any(isinstance(e, RunFailed) for e in events)


@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_iter_run_yields_the_failure_before_raising_it(error):
    class Failing(MockProvider):
        def complete(self, messages, tools):
            raise error("boom")

    run = Agent(Failing([])).iter_run("x")

    assert isinstance(next(run), RunStarted)
    assert isinstance(next(run), StateChanged)
    assert isinstance(next(run), RunFailed)
    with pytest.raises(error, match="boom"):
        next(run)


def test_restoring_a_checkpoint_clears_the_failure():
    agent = Agent(MockProvider([ValueError("boom"), say("ok")]))
    agent.start("x")
    saved = agent.checkpoint()
    with pytest.raises(ValueError, match="boom"):
        agent.step()

    agent.restore(saved)

    assert agent.failure is None
    with pytest.raises(RuntimeError, match="already running"):
        agent.start("y")


PIECES = st.text(alphabet="ab:/?#@&=%$'.", max_size=6)


@given(PIECES, PIECES, st.sampled_from(["https", "postgres"]), PIECES)
def test_no_part_of_a_url_that_can_hold_a_key_is_kept(before, after, scheme, tail):
    secret = f"{before}SECRET{after}"
    for url in (
        f"{scheme}://user:{secret}@host/{tail}",
        f"{scheme}://{secret}@host/@types/{tail}",
        f"{scheme}://abc/{secret}@host/{tail}",
        f"{scheme}://host/v1?{secret}",
        f"{scheme}://host/v1?a={tail}&key={secret}",
        f"{scheme}://host#token={secret}",
        f"/v1?{secret}",
        f"/v1#token={secret}",
        f"/v1#token={secret}?x=1",
        f"/v1#frag?{secret}",
        f"/callback#/access_token={secret}",
        f"?key={secret}",
    ):
        assert "SECRET" not in describe_error(ValueError(f"failed at {url} today"))


def test_a_path_in_an_error_is_kept_whole():
    text = "no such file: '/ws/C#/lr=0.1/issue#42.md'"
    assert describe_error(ValueError(text)) == f"ValueError: {text}"


def test_the_fallback_note_in_a_report_holds_no_key_either():
    broken = MockProvider([MalformedResponseError("https://h/v1?key=SECRET")])
    h = Harness(broken, fallback=MockProvider([say("ok")]), console=False)
    h.run("x")

    assert "fell back" in h.report()
    assert "SECRET" not in h.report()


def test_a_failed_run_keeps_its_checkpoint_and_resumes(tmp_path):
    path = tmp_path / "new" / "run.json"  # a missing folder is created
    script = [tool("current_time"), ValueError("net down")]
    with pytest.raises(ValueError, match="net down"):
        harness(script, checkpoint=path).run("x")

    assert harness([say("done")], checkpoint=path).resume() == "done"
    assert not path.exists()


def test_a_team_runs_again_after_a_member_failed():
    solo = Agent(MockProvider([ValueError("boom"), say("hi")]))
    team = Team({"solo": solo}, {}, set())
    with pytest.raises(ValueError, match="boom"):
        team.run("solo", "x")

    assert team.run("solo", "x") == "[stopped: no messages] hi"


def test_a_failed_member_keeps_its_earlier_conversation():
    solo = Agent(MockProvider([say("one"), ValueError("boom"), say("three")]))
    team = Team({"solo": solo}, {}, set())
    team.run("solo", "first")
    with pytest.raises(ValueError, match="boom"):
        team.run("solo", "second")

    team.run("solo", "third")

    said = [m.content for m in team.members["solo"].messages[1:]]
    prefix = "Message from user:\n"
    assert said == [f"{prefix}first", "one", f"{prefix}third", "three"]


def test_the_console_shows_a_failure():
    out, bus = io.StringIO(), EventBus()
    bus.subscribe(ConsolePrinter(out))

    with pytest.raises(ValueError, match="boom"):
        Agent(MockProvider([ValueError("boom")]), events=bus).run("x")

    assert "[failed] ValueError: boom" in out.getvalue()


# --- A reply cut off in the middle of a tool call (D251) -----------------------------------


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Let me check", "Let me check"),
        ("", "(no text: max_tokens)"),
        ("\n\n", "(no text: max_tokens)"),
    ],
)
def test_a_cut_off_tool_call_is_not_left_unanswered(text, kept):
    raw = [{"type": "tool_use", "id": "c-add", "name": "add", "input": {}}]
    agent = Agent(
        MockProvider([tool("add", stop="max_tokens", raw=raw, text=text), say("ok")])
    )

    assert agent.run("x") == f"[stopped: max_tokens] {text}"
    agent.follow_up("go on")
    agent.run_to_end()

    wire = AnthropicMessagesAdapter().to_wire(agent.messages, {})["messages"]
    assert wire[1] == {"role": "assistant", "content": [{"type": "text", "text": kept}]}


def test_an_empty_reply_does_not_break_the_next_follow_up():
    refusal = LLMResponse(Message("assistant", "", raw=[]), "refusal", Usage(1, 0, 0.0))
    agent = Agent(MockProvider([refusal, say("ok")]))
    agent.run("x")

    assert agent.messages[-1] == Message("assistant", "(no text: refusal)")


# --- Traces that miss a run's end or start (D252) ------------------------------------------


def outline(node):
    """A node as (label, children), to compare whole trees at a glance."""
    label = getattr(node, "name", None) or getattr(node, "model", None)
    if hasattr(node, "state"):
        label = f"{node.agent}:{node.state}"
    return label, [outline(c) for c in getattr(node, "children", [])]


def test_a_failed_sub_agent_does_not_swallow_its_parents_run(tmp_path):
    path = tmp_path / "new" / "trace.jsonl"
    h = harness(
        [tool("helper", task="x"), ValueError("boom"), say("parent answer")], trace=path
    )
    h.add_helper("helper", "Helps.")

    assert h.run("x") == "parent answer"

    trace = load_trace(path)
    assert [outline(c) for c in trace.children] == [
        (
            "agent:done",
            [("mock", []), ("helper", [("helper:failed", [])]), ("mock", [])],
        )
    ]
    [failed] = trace.children[0].children[1].children
    assert failed.answer == "ValueError: boom"
    report = HtmlReport()
    trace.accept(report)
    assert "ValueError: boom" in report.page()


def test_a_resumed_runs_costs_are_in_its_trace(tmp_path):
    saved, path = tmp_path / "run.json", tmp_path / "resumed.jsonl"
    harness([tool("current_time")], budget=0.005, checkpoint=saved).run("x")
    h = harness([say("done")], checkpoint=saved, trace=path)

    h.resume()

    trace, summary = load_trace(path), CostSummary()
    trace.accept(summary)
    assert [(r.agent, r.task, r.state) for r in trace.children] == [
        ("agent", "(resumed)", "done")
    ]
    assert summary.total().cost_usd == h.cost == pytest.approx(0.01)


def test_a_retried_step_continues_the_same_run(tmp_path):
    path, bus = tmp_path / "trace.jsonl", EventBus()
    bus.subscribe(JsonlTracer(path))
    agent = Agent(MockProvider([ValueError("blip"), say("ok")]), events=bus)
    with pytest.raises(ValueError, match="blip"):
        agent.run("x")
    agent.run_to_end()

    [run] = load_trace(path).children
    assert (run.state, run.answer, len(run.children)) == ("done", "ok", 1)


def started(agent, depth=0):
    return {"event": "RunStarted", "agent": agent, "depth": depth, "task": "t"}


def finished(agent, depth=0):
    return {
        "event": "RunFinished",
        "agent": agent,
        "depth": depth,
        "state": "done",
        "answer": "",
    }


def called_tool(agent, depth=0):
    call = {"name": "helper", "arguments": {}}
    return {
        "event": "ToolCalled",
        "agent": agent,
        "depth": depth,
        "call": call,
        "output": "",
    }


def failed(agent, depth=0):
    return {"event": "RunFailed", "agent": agent, "depth": depth, "error": "E: boom"}


def test_what_happens_outside_a_failed_run_does_not_join_it():
    message = {"event": "MessageRouted", "sender": "user", "to": "solo", "text": "2"}
    outside = {"agent": "", "depth": 0}
    records = [started("solo"), failed("solo"), called_tool(""), message | outside]

    run, routed = build_trace(records).children

    assert (outline(run), run.answer) == (("solo:failed", []), "E: boom")
    assert routed.text == "2"


def test_two_agents_taking_turns_on_one_bus_stay_apart(tmp_path):
    path, bus = tmp_path / "trace.jsonl", EventBus()
    bus.subscribe(JsonlTracer(path))
    main = Agent(MockProvider([tool("add", a=1, b=2), say("m")]), events=bus)
    other = Agent(MockProvider([say("o")]), events=bus, name="other")
    for event in main.iter_run("x"):
        if isinstance(event, ToolCalled):
            other.run("y")

    assert [outline(c) for c in load_trace(path).children] == [
        ("agent:done", [("mock", []), ("add", []), ("mock", [])]),
        ("other:done", [("mock", [])]),
    ]


def test_a_tool_call_from_a_thread_without_scope_is_kept():
    [run] = build_trace([started("main"), called_tool(""), finished("main")]).children

    assert outline(run) == ("main:done", [("helper", [])])


def test_a_retry_does_not_adopt_the_interrupted_sub_run():
    records = [
        started("main"),
        started("sub", 1),
        failed("sub", 1),
        failed("main"),
        called_tool("main"),  # the retry's first call, not the one that ran sub
        finished("main"),
    ]

    assert [outline(c) for c in build_trace(records).children] == [
        ("main:done", [("helper", [])]),
        ("sub:failed", []),
    ]


def called_model(agent, depth=0, tokens=1):
    return {
        "event": "ModelCalled",
        "agent": agent,
        "depth": depth,
        "model": "mock",
        "stop_reason": "end",
        "tool_calls": 0,
        "usage": {"input_tokens": tokens, "output_tokens": 0},
        "duration_s": 0.0,
    }


def test_another_agent_resumed_in_the_same_trace_is_its_own_run():
    records = [started("a"), failed("a"), called_model("b"), finished("b")]

    assert [outline(c) for c in build_trace(records).children] == [
        ("a:failed", []),
        ("b:done", [("mock", [])]),
    ]


@pytest.mark.parametrize("retried", ["sub", "other"])
def test_a_sub_run_cut_short_by_a_kill_stays_out_of_the_retried_call(retried):
    records = [
        started("main"),
        started("sub", 1),  # killed here; the resumed process runs the turn again
        started(retried, 1),
        finished(retried, 1),
        called_tool("main"),
    ]

    assert [outline(c) for c in build_trace(records).children] == [
        ("main:unfinished", [("helper", [(f"{retried}:done", [])])]),
        ("sub:unfinished", []),
    ]


@st.composite
def runs(draw, depth=0):
    """The event records of a run, with nested sub-agent runs."""
    name = f"agent{depth}"
    records = [started(name, depth)]
    for _ in range(draw(st.integers(1, 3))):
        records.append(called_model(name, depth, tokens=draw(st.integers(1, 99))))
        if depth < 3 and draw(st.booleans()):
            records += [*draw(runs(depth + 1)), called_tool(name, depth)]
    return [*records, draw(st.sampled_from([finished, failed]))(name, depth)]


@given(st.lists(runs(), min_size=1, max_size=3), st.data())
def test_no_cost_is_lost_or_counted_twice_whatever_is_missing(trace, data):
    # Lose starts, ends and tool calls anywhere, as kills and resumes do
    kept = [
        r
        for r in (r for run in trace for r in run)
        if r["event"] == "ModelCalled" or data.draw(st.booleans())
    ]
    summary = CostSummary()
    build_trace(kept).accept(summary)

    spent = [r["usage"]["input_tokens"] for r in kept if r["event"] == "ModelCalled"]
    total = summary.total()
    assert (total.model_calls, total.input_tokens) == (len(spent), sum(spent))


def test_a_killed_run_does_not_adopt_the_next_one_in_the_same_file():
    # Killed inside a sub-agent: neither run says it ended
    records = [started("main"), started("sub", 1), started("main"), finished("main")]

    trace = build_trace(records)

    assert [outline(c)[0] for c in trace.children] == [
        "main:unfinished",
        "sub:unfinished",  # its tool call never came, but its costs still count
        "main:done",
    ]


def test_a_sub_run_of_a_resumed_run_still_nests():
    records = [started("sub", 1), finished("sub", 1), called_tool("main")]

    [run] = build_trace(records).children

    assert outline(run) == ("main:unfinished", [("helper", [("sub:done", [])])])


def test_a_tool_call_outside_any_agent_is_left_out():
    assert build_trace([json.loads(json.dumps(called_tool("")))]).children == []


# --- Optional capabilities (D253) ----------------------------------------------------------


def test_only_the_real_toolbox_is_rewindable():
    box = Toolbox([], policy=PolicyChain.allow_all())

    assert can_rewind(box)
    assert not can_rewind(ToolboxView.read_only(box))


class Delegating:
    """A proxy that forwards everything it doesn't define through `__getattr__`."""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_a_delegating_proxy_keeps_undo_and_streaming(tmp_path):
    box = Toolbox(
        [ReadFile(tmp_path), WriteFile(tmp_path)], policy=PolicyChain.allow_all()
    )
    script = [tool("write_file", path="a.txt", content="new"), say("written")]
    agent = Agent(Delegating(MockProvider(script)), tools=Delegating(box), stream=True)
    agent.start("x")
    saved = agent.checkpoint()
    assert agent.run_to_end() == "written"
    assert (tmp_path / "a.txt").exists()

    agent.restore(saved)

    assert not (tmp_path / "a.txt").exists()


def test_a_provider_can_opt_out_of_streaming():
    class NoStream(MockProvider):
        stream = None

    assert Agent(NoStream([say("ok")]), stream=True).run("x") == "ok"


def test_a_planning_checkpoint_needs_a_planner():
    planner = PlannerAgent(MockProvider([]))
    planner.start("x")
    agent = Agent(MockProvider([]))
    agent.restore(planner.checkpoint(), files=False)

    with pytest.raises(TypeError, match="Agent can't continue a planning step"):
        agent.step()
