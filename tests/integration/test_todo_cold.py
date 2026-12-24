"""Run both halves in fresh interpreters, with a saved package configuration."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from kohakuterrarium.core.config.types import AgentConfig
from kohakuterrarium.core.conversation.conversation import Conversation
from kohakuterrarium.session.resume.resume import resume_agent
from kohakuterrarium.session.store import SessionStore
from kohakuterrarium.terrarium.engine.engine import Terrarium
from kohakuterrarium.testing.llm import ScriptedLLM


async def create(path):
    from test_todo_history import Planner

    config = AgentConfig(
        name="planner",
        agent_path=path.parent,
        system_prompt="test",
        plugins=[
            {
                "name": "todo",
                "type": "package",
                "module": "kt_biome.plugins.todo",
                "class": "TodoPlugin",
            }
        ],
    )
    async with Terrarium() as engine:
        creature = await engine.add_creature(
            config,
            llm=Planner(["planning", "updated", "alternate", "original"]),
            io="headless",
            session=path,
        )
        agent = creature.agent
        assert "update_plan" in agent.tools, agent.config.plugins
        if path.stem == "midturn":
            # Exit at the boundary between dispatching the result and completing the turn.
            original = agent._session_output.on_activity_with_metadata

            def interrupt(kind, detail, metadata):
                original(kind, detail, metadata)
                if kind == "tool_done":
                    os._exit(73)

            agent._session_output.on_activity_with_metadata = interrupt
        await agent.inject_input("start")
        if path.stem == "crash":
            # Skip all finally blocks, including engine shutdown and store.close().
            os._exit(73)
        if path.stem in ("original", "alternate"):
            await agent.regenerate_last_response(turn_index=1)
            if path.stem == "original":
                await agent.inject_input("back to original", branch_view={1: 1})
        await engine.remove_creature(creature)
        agent.session_store.close()
    if path.stem == "timer":
        store = SessionStore(path)
        store.state["planner:triggers"] = [
            {
                "trigger_id": "cold",
                "module": "kohakuterrarium.modules.trigger.timer",
                "type": "TimerTrigger",
                "data": {
                    "interval": 0.5,
                    "prompt": "timer wake",
                    "immediate": False,
                },
            }
        ]
        store.close()


async def resume(path):
    llm = ScriptedLLM(["continued", "done"])
    agent, store = resume_agent(path, io_mode="plain", llm=llm)
    try:
        await agent.start()
        assert "update_plan" in agent.tools
        if path.stem == "timer":
            # Standalone start() does not run the input driver. Restore its
            # pending triggers without polling stdin in the child process.
            assert agent._pending_resume_triggers
            await agent._restore_triggers(agent._pending_resume_triggers)

            async def first_call():
                while not llm.call_log:
                    await asyncio.sleep(0.02)

            await asyncio.wait_for(first_call(), timeout=8)
            assert "timer wake" in str(llm.call_log[0])
        else:
            await agent.inject_input("continue")
        reminders = [
            m for m in llm.call_log[0] if "[Plan reminder]" in str(m["content"])
        ]
        if path.stem == "alternate":
            assert not reminders
        elif path.stem in ("crash", "midturn"):
            assert len(reminders) <= 1
            assert all("check edits" in m["content"] for m in reminders)
            await agent._session_output.drain()
            assert any(
                e.get("content") == "continue"
                for e in store.get_events("planner")
                if e["type"] == "user_message"
            )
        else:
            assert (
                len(reminders) == 1 and "check edits" in reminders[0]["content"]
            ), reminders
    finally:
        await agent.stop()
        store.close()


@pytest.mark.skipif(
    not hasattr(Conversation, "history_token"),
    reason="reminders need a KohakuTerrarium newer than 2.2.7",
)
@pytest.mark.parametrize(
    "scenario", ["cold", "timer", "crash", "midturn", "original", "alternate"]
)
def test_cold_resume(tmp_path, scenario):
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(sys.path),
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
    )
    for action in ("create", "resume"):
        result = subprocess.run(
            [sys.executable, __file__, action, str(tmp_path / f"{scenario}.kohakutr")],
            env=env,
            check=False,
            timeout=40,
        )
        assert result.returncode == (
            73 if action == "create" and scenario in ("crash", "midturn") else 0
        )


if __name__ == "__main__":
    asyncio.run((create if sys.argv[1] == "create" else resume)(Path(sys.argv[2])))
