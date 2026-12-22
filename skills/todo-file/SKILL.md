---
name: todo-file
description: 'Maintain a user-editable project plan when requested or when the repository uses one. Prefer update_plan for session-only tracking if available.'
license: KohakuTerrarium License 1.0
paths:
  - "todo.md"
  - "plan.md"
  - "TODO.md"
  - "PLAN.md"
---

# todo-file

Use this skill to maintain a checkbox-style task list in a plain
markdown file the user can read and edit alongside the agent.

## When

Read the relevant existing plan and repository instructions first. A spec,
roadmap or project checklist keeps its own format, approval rules and scope.
Do not migrate, replace, or mirror it automatically. A matching filename
alone is not a request to edit it. If useful, reference just the active
milestone in `update_plan`; recheck the file before acting after a branch
switch or resume. A completed session step does not close a project item.

When `update_plan` is available, use it for temporary working steps. Only
create a file when requested or required by the project. Without that tool,
consider a new file when:

- The user says "plan this out first", "break it down", or
  "let's track subtasks".
- The task has 3+ independent subtasks.
- The task will likely span multiple agent turns.

Skip the file when the whole task fits in one or two tool calls.

## Shape

For a new file without a project convention, use `<cwd>/todo.md`.
The following shape and discipline apply to this new file only:

```markdown
# Task: <short title>

Goal: <one-paragraph description of what "done" looks like.>

## Open
- [ ] subtask one
- [ ] subtask two

## Done
- [x] first preflight step
```

One line per subtask. Tick with `[x]` when finished — keep done items
in the Done section so the open list stays short.

## Discipline

- **Before starting work**: append the task list to the file and show
  the user before acting on it.
- **Between turns**: update one box at a time. A partially complete
  file is better than a stale one.
- **On completion**: move every item to Done and leave a final
  "Complete" note at the top.

Do not use this skill as a substitute for the agent's own
scratchpad / working memory — it is for user-visible task tracking.
