---
name: war-room
description: >-
  Runs a war room: a multi-session effort where the agent charts the route in `wr`, sends subagents to explore, and gets the user's decisions. Use when the user starts, resumes, or mentions a war room. Not for one-off code edits or Jira tickets. For the main agent only; a session or subagent working one ticket from a brief should not load this.
---

# War Room

A war room charts a multi-session effort through fog to a **destination**. You keep the **map** (the room in `wr`: phases, tickets, decisions, fog, rules, docs) current, choose what is next, and send subagents out. The user makes every call.

## Start or resume

- Cold start: `wr resume -r <slug>`. It and other `wr` reads must be enough for a fresh agent. If they are not, fix the room or this skill; write no session notes.
- New room: `wr room init <slug> --destination "..."`. Take the destination as given. If one session can finish the work, skip the room.
- Every state change goes through `wr`, always with `-r <slug>`; `wr <cmd> --help` has the flags. Keep entries small; long content goes in `wr doc add`.
- Phases: plan with `wr phase plan`, switch with `wr phase set`.

## Chart the map

- Place each unknown: **fog** (`wr fog add`) while vague, a **ticket** once its question fits one sentence, **out** (`wr out add --why`) when past the destination. Nothing lives only in chat.
- Every ticket fits one session. `wr ticket add` takes a phase or `--until`; wire `--blocked-by` so `wr ready` shows the frontier.
- Standing conventions are rules: `wr rule add "..." --for all|impl|research|grilling`. Impl rules inject whenever an agent picks up an impl ticket.
- Smallest change that reaches the destination. Raise new ideas as questions.

## Explore with a fleet

- You stay on wayfinding. Send fast-tier subagents in parallel for broad research and exploration, one question each. Never ask the user a fact a subagent can look up.
- Read exact files yourself for design critique, root causes, and the user's code feedback.
- You claim a ticket on dispatch (`wr ticket claim`) and close it (`wr ticket close --answer`). Subagents never claim, close, or ask the user: they save findings with `wr doc add` and return a pointer, or return their question to you.
- Launch every unblocked AFK ticket in waves; bring HITL questions once the AFK frontier is clear. End every turn with what is next.

## Decide

- Grill with the `grilling` skill, starting from `wr grill <ticket>`. Recommendations use concrete numbers from data, never invented ones.
- Record a decision only after the user's explicit yes in this chat: `wr decision add "..." --topic <t> --detail "<why>"` or `wr ticket close <id> --decide "..." --topic <t> --detail "<why>"`.
- Every decision carries `Why: chosen because X; rejected Y because Z; costs W.`
- Before locking a decision that depends on a field, check the field exists or how it is computed.
- An ambiguous or impossible spec point is a blocker, returned as a question, never a silent fallback.

## Build

- When nothing is left to decide: freeze the design as decisions and `--kind design` docs, set `--for impl` rules, and write `impl` tickets. A ticket's `--question` is its whole brief: repo, worktree and branch, files, done-when, and `wr read D<n>` pointers.
- When the user says go, each impl ticket runs in its own new session that reads its brief with `wr read <ticket> -r <slug>`. Never nest an orchestrator inside another.

## Subagent brief

```text
Room: -r <slug>   Ticket: <id>
Scope: <repo/dir/files>
Question: <one question>
Output: <table / verdict / patch>
Save findings: wr doc add <doc_id> --kind research --title "..." --stdin -r <slug>
Do not claim or close tickets. Do not ask the user; return your question instead.
Return two lines: the verdict, then `wr read <doc_id> -r <slug>`.
```
