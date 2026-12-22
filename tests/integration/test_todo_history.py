"""Exercise the creature loop and persistent branch history without a network provider."""

from kohakuterrarium.builtins.user_commands.clear import _do_clear
from kohakuterrarium.core.config.types import AgentConfig
from kohakuterrarium.llm.base import NativeToolCall
from kohakuterrarium.modules.user_command.base import UserCommandContext
from kohakuterrarium.terrarium.engine.engine import Terrarium
from kohakuterrarium.testing.llm import ScriptedLLM

from kt_biome.plugins.todo import TodoPlugin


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


async def test_tool_guidance_tracks_visibility(tmp_path):
    llm = ScriptedLLM(["ready", "ok"])
    async with Terrarium() as engine:
        creature = await engine.add_creature(
            AgentConfig(name="planner", agent_path=tmp_path, system_prompt="test"),
            plugins=[TodoPlugin()],
            llm=llm,
            io="headless",
            session=tmp_path / "test.kohakutr",
        )
        agent = creature.agent
        hint = "use update_plan for your working to-do list"
        await agent.inject_input("hello")
        assert hint in str(llm.last_messages)
        agent.set_tool_enabled("update_plan", False)
        await agent.inject_input("hello again")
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
        await _do_clear(UserCommandContext(agent=agent))
        await agent.inject_input("new task")
        assert not any(
            "[Plan reminder]" in str(m.get("content")) for m in llm.last_messages
        )
