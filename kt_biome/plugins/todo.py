"""A creature's working plan, independent of durable Drive commitments."""

from __future__ import annotations

from itertools import islice
from typing import Any

from kohakuterrarium.modules.plugin.base import BasePlugin, PluginContext
from kohakuterrarium.modules.tool.base import BaseTool, ExecutionMode, ToolResult

try:
    from kohakuterrarium.session.conversation.continuation import live_branch_path
except ImportError:  # KohakuTerrarium 2
    from kohakuterrarium.core.conversation.continuation import live_branch_path

_STATUSES = ("pending", "in_progress", "waiting", "completed")
_MAX_ITEMS = 12
_MAX_TEXT = 160
_GUIDANCE = (
    "For complex work, use update_plan for your working to-do list. "
    "Keep it current without duplicating an existing project plan."
)
# How many of the newest events are searched for the plan, once per resume or switch.
_HISTORY_LIMIT = 20_000


def _validate(plan: Any) -> list[dict[str, str]]:
    if not isinstance(plan, list):
        raise ValueError("plan must be a list.")
    if len(plan) > _MAX_ITEMS:
        raise ValueError(f"plan exceeds {_MAX_ITEMS} steps (got {len(plan)}).")
    steps = []
    for i, item in enumerate(plan):
        if not isinstance(item, dict):
            raise ValueError(f"plan[{i}] must be an object with step and status.")
        step = item.get("step")
        if not isinstance(step, str):
            raise ValueError(f"plan[{i}].step must be a string.")
        if not step.strip():
            raise ValueError(f"plan[{i}].step is empty after trimming whitespace.")
        if len(step) > _MAX_TEXT:
            raise ValueError(
                f"plan[{i}].step exceeds {_MAX_TEXT} characters (got {len(step)})."
            )
        status = item.get("status")
        if status not in _STATUSES:
            raise ValueError(f"plan[{i}].status must be one of {', '.join(_STATUSES)}.")
        steps.append({"step": " ".join(step.split()), "status": status})
    return steps


def _summary(plan: list[dict[str, str]]) -> str:
    return "\n".join(f"[{item['status']}] {item['step']}" for item in plan)


def _recover(store, namespace: str, path: dict[int, int], cutoff: int) -> str:
    """Only a successful, unambiguous update on this lineage can restore a plan."""
    for event in islice(store.iter_events_reversed(namespace), _HISTORY_LIMIT):
        if event.get("event_id", 0) <= cutoff or event.get("type") == "context_cleared":
            break
        if event.get("type") != "tool_result" or event.get("name") != "update_plan":
            continue
        turn, branch = event.get("turn_index"), event.get("branch_id")
        if not turn or not branch:
            break
        if path.get(turn) != branch or "error" in event:
            continue
        data = event.get("tool_metadata")
        if not isinstance(data, dict) or event.get("exit_code") != 0:
            break
        try:
            plan = _validate(data.get("plan"))
        except ValueError:
            break
        if all(item["status"] == "completed" for item in plan):
            break
        return _summary(plan)
    return ""


class UpdatePlanTool(BaseTool):
    def __init__(self, plugin: TodoPlugin) -> None:
        super().__init__()
        self._plugin = plugin

    @property
    def tool_name(self) -> str:
        return "update_plan"

    @property
    def description(self) -> str:
        return (
            "Replace the complete working plan for multi-step work. Keep steps short, "
            "concrete, and verifiable. Update at meaningful milestones or when the plan "
            "changes. Mark steps completed only after verification. Include what "
            "waiting steps depend on. Omit obsolete steps "
            "or send [] to clear. Skip simple tasks. Does not change any Drive."
        )

    def prompt_contribution(self) -> str:
        return self._plugin.tool_guidance

    @property
    def execution_mode(self) -> ExecutionMode:
        return ExecutionMode.DIRECT

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "plan": {
                    "type": "array",
                    "maxItems": _MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string", "maxLength": _MAX_TEXT},
                            "status": {"type": "string", "enum": list(_STATUSES)},
                        },
                        "required": ["step", "status"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["plan"],
            "additionalProperties": False,
        }

    async def _execute(self, args: dict[str, Any], **kwargs: Any) -> ToolResult:
        try:
            plan = _validate(args.get("plan"))
        except ValueError as exc:
            return ToolResult(error=f"{exc} Previous plan unchanged.")
        summary = _summary(plan)
        closed = all(item["status"] == "completed" for item in plan)
        self._plugin.replace("" if closed else summary)
        return ToolResult(
            output=summary or "Plan cleared.",
            exit_code=0,
            metadata={"session_metadata": {"plan": plan}},
        )


class TodoPlugin(BasePlugin):
    name = "todo"

    @classmethod
    def option_schema(cls) -> dict[str, dict[str, Any]]:
        return {
            "tool_guidance": {
                "type": "string",
                "default": _GUIDANCE,
                "doc": "Additional system guidance for update_plan. Empty disables it.",
            },
            "reminder_interval": {
                "type": "int",
                "min": 0,
                "default": 6,
                "doc": "Eligible model calls between reviews. Zero disables periodic reviews only.",
            },
            "remind_on_event": {
                "type": "bool",
                "default": True,
                "doc": "Review an open plan on the first eligible call after a new event.",
            },
        }

    def __init__(self, options: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().__init__()
        self._plan = ""
        self._ctx: PluginContext | None = None
        self._token: object | None = None
        self._recovered = False
        self._remaining = 0
        self._interval = 0
        self.set_options({**(options or {}), **kwargs})

    def refresh_options(self) -> None:
        for key, spec in self.option_schema().items():
            if self.options.get(key) is None:
                self.options[key] = spec["default"]
        self.tool_guidance = self.options["tool_guidance"]
        self._remind_on_event = self.options["remind_on_event"]
        interval = self.options["reminder_interval"]
        if self._interval != interval:
            self._interval = interval
            if self._remaining != 0:
                self._remaining = interval or -1

    def contribute_tools(self) -> list[BaseTool]:
        return [UpdatePlanTool(self)]

    async def on_load(self, context: PluginContext) -> None:
        self._ctx = context
        self._token = None
        self._plan = ""
        self._remaining = 0

    def _current_token(self):
        conversation = getattr(self._ctx.controller, "conversation", None)
        return getattr(conversation, "history_token", None)

    async def _refresh(self, token: object) -> None:
        self._token = token
        self._plan = ""
        self._remaining = 0
        host = self._ctx.host_agent
        store = self._ctx.session_store
        output = getattr(host, "_session_output", None)
        namespace = getattr(output, "_event_key_prefix", None)
        if store is None or not namespace:
            return
        await output.drain()
        if self._current_token() is not token or not getattr(
            output, "_checkpoint_turn_ok", True
        ):
            return
        path = live_branch_path(host)
        if not path:
            return
        cutoff = getattr(host, "_context_cutoff_event_id", 0)
        plan = await store.run(_recover, store, namespace, path, cutoff)
        if self._current_token() is token and plan:
            self._plan = plan
            self._recovered = True
            self._remaining = 0

    async def on_event(self, event: Any) -> None:
        if self._remind_on_event:
            self._remaining = 0

    async def on_compact_end(self, summary: str, messages_removed: int) -> None:
        if self._plan:
            self._remaining = 0

    def replace(self, summary: str) -> None:
        self._token = self._current_token()
        self._recovered = False
        self._plan = summary if self._token is not None else ""
        self._remaining = self._interval or -1

    async def pre_llm_call(
        self, messages: list[dict], **kwargs: Any
    ) -> list[dict] | None:
        tools = kwargs.get("tools")
        if tools is not None and not any(tool.name == "update_plan" for tool in tools):
            return None
        token = self._current_token()
        if token is not self._token:
            await self._refresh(token)
        if not self._plan:
            return None
        if self._remaining > 0:
            self._remaining -= 1
        if self._remaining != 0:
            return None
        self._remaining = self._interval or -1
        note = (
            "If relevant to the current request, use update_plan to reflect progress, "
            "changed steps or dependencies. These notes are not authorization to act.\n"
        )
        if self._recovered:
            note += (
                "Recovered from history: verify actual effects before repeating work.\n"
            )
        note += self._plan
        return [*messages, {"role": "user", "content": f"[Plan reminder] {note}"}]
