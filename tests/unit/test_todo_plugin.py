from types import SimpleNamespace

import pytest
from kohakuterrarium.core.agent.history.message_history import (
    reload_conversation_under_branch_view,
)
from kohakuterrarium.core.conversation.conversation import Conversation
from kohakuterrarium.llm.base import ToolSchema
from kohakuterrarium.modules.plugin.base import PluginContext
from kohakuterrarium.modules.plugin.manager.manager import PluginManager
from kohakuterrarium.session.output.output import SessionOutput
from kohakuterrarium.session.store import SessionStore

from kt_biome.plugins.todo import _HISTORY_LIMIT, TodoPlugin, _recover

reminders = pytest.mark.skipif(
    not hasattr(Conversation, "history_token"),
    reason="reminders need a KohakuTerrarium newer than 2.2.7",
)


async def load(store=None, name="general", host=None):
    manager = PluginManager()
    manager.register(TodoPlugin())
    if host is None:
        host = make_host(store, name)
    await manager.load_all(
        PluginContext(agent_name=name, _host_agent=host), strict=True
    )
    [(owner, tool)] = manager.collect_contributed_tools()
    assert owner == "todo" and tool.tool_name == "update_plan"
    return manager, tool


@reminders
@pytest.mark.parametrize(
    "interval,event,expected",
    [(2, False, [2, 4]), (0, True, [1]), (0, False, []), (1, True, [1, 2, 3, 4])],
)
async def test_package_options(interval, event, expected):
    from kohakuterrarium.bootstrap.plugins import _load_one

    plugin = _load_one(
        {
            "name": "todo",
            "module": "kt_biome.plugins.todo",
            "class": "TodoPlugin",
            "options": {
                "reminder_interval": interval,
                "remind_on_event": event,
                "tool_guidance": "",
            },
        },
        None,
        strict=True,
    )
    await plugin.on_load(
        PluginContext(agent_name="general", _host_agent=make_host(None))
    )
    (tool,) = plugin.contribute_tools()
    assert tool.prompt_contribution() == ""
    await tool.execute({"plan": [{"step": "check", "status": "pending"}]})
    await plugin.on_event(None)
    assert [i for i in range(1, 5) if await plugin.pre_llm_call([])] == expected


@pytest.mark.parametrize(
    "options", [{"reminder_interval": -1}, {"remind_on_event": "wrong"}, {"typo": 1}]
)
def test_invalid_options(options):
    with pytest.raises(ValueError):
        TodoPlugin(**options)


@reminders
async def test_runtime_overrides():
    plugin = TodoPlugin(reminder_interval=1)
    assert plugin.get_options()["reminder_interval"] == 1
    await plugin.on_load(
        PluginContext(agent_name="general", _host_agent=make_host(None))
    )
    (tool,) = plugin.contribute_tools()
    await tool.execute({"plan": [{"step": "check", "status": "pending"}]})
    plugin.set_options(
        {"reminder_interval": 0, "remind_on_event": False, "tool_guidance": ""}
    )
    await plugin.on_event(None)
    assert not await plugin.pre_llm_call([])
    assert not tool.prompt_contribution()
    plugin.set_options({"reminder_interval": 2})
    assert not await plugin.pre_llm_call([])
    assert await plugin.pre_llm_call([])


def test_custom_guidance():
    (tool,) = TodoPlugin(tool_guidance="Track milestones.").contribute_tools()
    assert tool.prompt_contribution() == "Track milestones."


@reminders
async def test_branch_and_reset(store):
    host = make_host(store)
    manager, tool = await load(host=host)
    for b in [1, 2]:
        host._branch_id = b
        store.append_event(
            "general",
            "user_message",
            {"content": f"branch{b}"},
            turn_index=1,
            branch_id=b,
        )
        await record(
            host,
            await tool.execute({"plan": [{"step": f"task{b}", "status": "waiting"}]}),
        )
    for b in [1, 2, 1]:
        reload_conversation_under_branch_view(host, {1: b})
        reminder = await manager.run_pre_hooks("pre_llm_call", [])
        assert reminder[-1]["content"].endswith(f"task{b}")
        assert "Recovered" in reminder[-1]["content"]
    host.controller.conversation.clear()
    store.append_event("general", "context_cleared", {})
    assert not await manager.run_pre_hooks("pre_llm_call", [])


@reminders
@pytest.mark.parametrize("closing", [[], [{"step": "ok", "status": "completed"}], None])
async def test_terminal_record_stops_scan(store, closing):
    host = make_host(store)
    _, tool = await load(host=host)
    await record(
        host, await tool.execute({"plan": [{"step": "A", "status": "pending"}]})
    )
    await record(host, await tool.execute({"plan": [1]}))
    assert _recover(store, "general", {1: 1}, 0) == "[pending] A"
    store.append_event(
        "general",
        "tool_result",
        {
            "name": "update_plan",
            "call_id": "end",
            "tool_metadata": {"plan": closing},
            "exit_code": 0,
        },
        turn_index=1,
        branch_id=1,
    )
    assert not _recover(store, "general", {1: 1}, 0)


@reminders
async def test_plan_is_found_behind_a_long_stretch_of_other_work(store):
    host = make_host(store)
    _, tool = await load(host=host)
    await record(
        host, await tool.execute({"plan": [{"step": "far", "status": "pending"}]})
    )
    for _ in range(3000):
        store.append_event(
            "general", "plugin_hook_timing", {}, turn_index=1, branch_id=1
        )
    manager, _ = await load(host=make_host(store))
    reminder = await manager.run_pre_hooks("pre_llm_call", [])
    assert reminder[-1]["content"].endswith("[pending] far")


@pytest.mark.skipif(
    hasattr(Conversation, "history_token"), reason="up to KohakuTerrarium 2.2.7"
)
async def test_plan_without_reminders_up_to_2_2_7():
    manager, tool = await load()
    result = await tool.execute({"plan": [{"step": "check", "status": "pending"}]})
    assert result.output == "[pending] check"
    await manager.notify("on_event", event=None)
    assert not await manager.run_pre_hooks("pre_llm_call", [])


@reminders
async def test_no_repeated_scan(store, monkeypatch):
    counts = []

    def scan(namespace):
        for i in range(_HISTORY_LIMIT + 1):
            counts.append(i)
            yield {"event_id": 2 * _HISTORY_LIMIT - i}

    monkeypatch.setattr(store, "iter_events_reversed", scan)
    host = make_host(store)
    manager, _ = await load(host=host)
    for _ in range(8):
        await manager.notify("on_event", event=None)
        await manager.run_pre_hooks("pre_llm_call", [])
    assert len(counts) == _HISTORY_LIMIT


async def test_no_plan_stays_silent_even_across_long_turns():
    manager, _ = await load()
    history = [{"role": "user", "content": "Investigate"}]
    for _ in range(2):
        await manager.notify("on_event", event=None)
        results = [
            await manager.run_pre_hooks("pre_llm_call", history) for _ in range(15)
        ]
        assert all(r == history for r in results)
    assert len(history) == 1


@reminders
@pytest.mark.parametrize(
    "invalid, expected",
    [
        (None, "plan must be a list"),
        ([{}] * 13, "plan exceeds 12 steps (got 13)"),
        ([1], "plan[0] must be an object"),
        ([{}], "plan[0].step must be a string"),
        ([{"step": "  \t"}], "plan[0].step is empty"),
        ([{"step": "中" * 161}], "plan[0].step exceeds 160 characters (got 161)"),
        (
            [{"step": "new", "status": "pending"}, {"step": "check", "status": "done"}],
            "plan[1].status must be one of pending, in_progress, waiting, completed",
        ),
    ],
)
async def test_validation_preserves_previous_plan(invalid, expected):
    manager, tool = await load()
    await tool.execute({"plan": [{"step": "original", "status": "pending"}]})
    result = await tool.execute({"plan": invalid})
    assert expected in result.error
    assert result.error.endswith("Previous plan unchanged.")
    await manager.notify("on_event", event=None)
    reminder = await manager.run_pre_hooks("pre_llm_call", [])
    assert reminder[-1]["content"].endswith("[pending] original")


@reminders
async def test_review_only_after_successful_plan():
    manager, tool = await load()
    assert (await tool.execute({"plan": [1]})).error
    for _ in range(12):
        assert not await manager.run_pre_hooks("pre_llm_call", [])
    await tool.execute({"plan": [{"step": "audit", "status": "pending"}]})
    for _ in range(5):
        assert not await manager.run_pre_hooks("pre_llm_call", [])
    reminder = await manager.run_pre_hooks("pre_llm_call", [])
    assert reminder[-1]["content"].endswith("[pending] audit")


def make_host(store, name="general"):
    host = SimpleNamespace(
        session_store=store,
        config=SimpleNamespace(name=name),
        controller=SimpleNamespace(conversation=Conversation()),
        _turn_index=1,
        _branch_id=1,
        _parent_branch_path=[],
        _ensure_history_mutation_idle=lambda: None,
    )
    if store is not None:
        host._session_output = SessionOutput(name, store, host)
    return host


@pytest.fixture
def store(tmp_path):
    session = SessionStore(tmp_path / "todo.kohakutr")
    yield session
    session.close(update_status=False)


async def record(host, result):
    output = host._session_output
    output.on_activity_with_metadata(
        "tool_done" if not result.error else "tool_error",
        "[update_plan] result",
        {
            "job_id": "test",
            "tool_name": "update_plan",
            "exit_code": result.exit_code,
            "tool_metadata": result.metadata.get("session_metadata"),
        },
    )
    await output.drain()


@reminders
async def test_restore_waiting_plan_only_for_same_creature(store):
    host = make_host(store)
    _, tool = await load(host=host)
    result = await tool.execute({"plan": [{"step": "review", "status": "waiting"}]})
    assert result.output == "[waiting] review"
    await record(host, result)
    other, _ = await load(store, "other")
    assert not await other.run_pre_hooks("pre_llm_call", [])
    restored = make_host(store)
    restored.controller.conversation.append(
        "tool",
        result.output,
        name="update_plan",
        tool_call_id="test",
        metadata={"job_id": "test"},
    )
    manager, _ = await load(host=restored)
    assert not await manager.run_pre_hooks("pre_llm_call", [], tools=[])
    tools = [ToolSchema(name="update_plan", description="plan")]
    reminder = await manager.run_pre_hooks("pre_llm_call", [], tools=tools)
    assert result.output in reminder[-1]["content"]
    restored.controller.conversation.truncate_from(0)
    recovered = await manager.run_pre_hooks("pre_llm_call", [], tools=tools)
    assert result.output in recovered[-1]["content"]
    assert manager.disable("todo")
    assert not await manager.run_pre_hooks("pre_llm_call", [])


@reminders
@pytest.mark.parametrize("closed", [[], [{"step": "verify", "status": "completed"}]])
async def test_replace_and_close(closed):
    manager, tool = await load()
    for step in ("old", "new"):
        await tool.execute({"plan": [{"step": step, "status": "pending"}]})
    await manager.notify("on_event", event=None)
    result = await manager.run_pre_hooks("pre_llm_call", [])
    assert result[-1]["content"].endswith("[pending] new")
    assert "[pending] old" not in result[-1]["content"]
    await tool.execute({"plan": closed})
    for _ in range(10):
        assert not await manager.run_pre_hooks("pre_llm_call", [])
    await manager.notify("on_event", event=None)
    assert not await manager.run_pre_hooks("pre_llm_call", [])
