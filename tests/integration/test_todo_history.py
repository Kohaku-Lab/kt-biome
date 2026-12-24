"""Exercise the creature loop and persistent branch history without a network provider."""

import pytest
from kohakuterrarium.builtins.user_commands.clear import ClearCommand
from kohakuterrarium.core.config.types import AgentConfig
from kohakuterrarium.core.conversation.conversation import Conversation
from kohakuterrarium.llm.base import NativeToolCall
from kohakuterrarium.modules.user_command.base import UserCommandContext
from kohakuterrarium.terrarium.engine.engine import Terrarium
from kohakuterrarium.testing.llm import ScriptedLLM

from kt_biome.plugins.todo import TodoPlugin

pytestmark = pytest.mark.skipif(
    not hasattr(Conversation, "history_token"),
    reason="reminders need a KohakuTerrarium newer than 2.2.7",
)


class Planner(ScriptedLLM):
    @property
    def last_tool_calls(self):
        if self.call_count == 1:
            return [
                NativeToolCall(
                    "id1",
                    "update_plan",
                    '{"plan":[{"step":"check edits","status":"pending"}]}',
                )
            ]
        return []


async def test_in_memory_plan_compaction_and_tool_visibility(tmp_path):
    llm = Planner(
        ["planning", "updated", "one", "two", "three", "four", "summary", "ok", "done"]
    )
    async with Terrarium() as engine:
        creature = await engine.add_creature(
            AgentConfig(
                name="planner",
                agent_path=tmp_path,
                system_prompt="test",
                compact={"keep_recent_turns": 1},
            ),
            # Only compaction should trigger the next reminder.
            plugins=[
                TodoPlugin(
                    remind_on_event=False,
                    reminder_interval=0,
                    tool_guidance="Track milestones here.",
                )
            ],
            llm=llm,
            io="headless",
            session=None,
        )
        agent = creature.agent
        assert agent.session_store is None
        for turn in ("start", "one", "two", "three", "four"):
            await agent.inject_input(turn)
        hint = "Track milestones here."
        assert hint in str(llm.last_messages)
        assert "[Plan reminder]" not in str(llm.last_messages)

        conversation = agent.controller.conversation
        before = len(conversation.get_messages())
        assert agent.compact_manager.trigger_compact()
        await agent.compact_manager.wait_for_current()
        assert len(conversation.get_messages()) < before
        assert not any(m.name == "update_plan" for m in conversation.get_messages())

        await agent.inject_input("continue")
        assert any(
            "[Plan reminder]" in str(m.get("content"))
            and "[pending] check edits" in str(m.get("content"))
            for m in llm.last_messages
        )
        agent.set_tool_enabled("update_plan", False)
        await agent.inject_input("finish")
        assert hint not in str(llm.last_messages)


async def test_plan_round_trip(tmp_path):
    llm = Planner(["planning", "updated", "followup", "alternate", "restored", "fresh"])
    async with Terrarium() as engine:
        creature = await engine.add_creature(
            AgentConfig(name="planner", agent_path=tmp_path, system_prompt="test"),
            plugins=[TodoPlugin()],
            llm=llm,
            io="headless",
            session=tmp_path / "test.kohakutr",
        )
        agent = creature.agent
        await agent.inject_input("start")
        await agent._session_output.drain()
        events = list(agent.session_store.get_events("planner"))
        results = [e for e in events if e["type"] == "tool_result"]
        assert results and not results[0].get("error"), results
        assert results[0]["tool_metadata"]["plan"][0]["step"] == "check edits"
        await agent.inject_input("followup")
        assert any(
            "[Plan reminder]" in str(m.get("content")) for m in llm.last_messages
        )
        await agent.regenerate_last_response(turn_index=1)
        assert not any(
            "[Plan reminder]" in str(m.get("content")) for m in llm.last_messages
        )
        await agent.inject_input("continue", branch_view={1: 1})
        assert any(
            "Recovered from history" in str(m.get("content"))
            and "check edits" in str(m.get("content"))
            for m in llm.last_messages
        )
        await ClearCommand().execute("--force", UserCommandContext(agent=agent))
        await agent.inject_input("new task")
        assert not any(
            "[Plan reminder]" in str(m.get("content")) for m in llm.last_messages
        )
