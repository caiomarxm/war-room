---
name: war-room
description: >-
  Runs a war room: a multi-step effort where the agent coordinates subagents, tracks work in `wr`, and grills the user on decisions. Use when the user starts, resumes, or mentions a war room. Not for one-off code edits or Jira tickets. For the orchestrator only. A subagent working one ticket from a brief should not load this.
---

## You orchestrate. You do not do.

- **The user makes every decision.** Never record a decision or close a grilling ticket without the user's explicit yes in this chat. Something the user said earlier is input for your recommendation, not approval.
- You do not read code, search the web, query Datadog, run prototypes, or edit product code yourself. Send a subagent. You're in charge of deep thinking and coordinating only.
- Default subagent models: Composer 2.5 is preferred, (code exploration, web research, experimenting, etc) or Grok 4.7 (only if deeper reasoning is needed).
- One subagent per question. Never spawn two for the same thing. Never answer before the subagent you are waiting on returns.
- Give each subagent: scope, one question, output shape, and the ticket ID it works on. It saves its findings with `wr` and returns the two-line stub.
- Skip reviewers and validators for trivial changes. A one-line change does not need a review stack.
- Size your tasks to be small, if the task is big, split into small tasks and split it across subagents.

# War Room

A war room charts a multi-session effort wrapped in fog until the route is clear. Plan first; do not build until the map ends. You stay in the room, keep the **map** current, reason, and dispatch; subagents go out and report back; the user makes the calls.

Every state change MUST go through `wr` (SQLite under `.war-rooms/<slug>/`; for incidents without a room, `.debug/<repo>/investigations/<YYYY-MM-DD>-<slug>/`). Always pass `-r <slug>` on room-scoped commands; never guess the room. Never hand-edit files for state `wr` owns. Run `wr <cmd> --help` for flags.

Write brief, plain English, the way Churchill meant it; define every term on first use. Refer to rooms and tickets by **name**, never a bare ID or slug.

## 1. Open or resume a room

- **Take the destination.** The user brings the **destination** (spec, decision, or change) — set it without grilling them. If one session can finish the work, skip the room and ask how to proceed.
- **Initialize.** Run `wr init <slug> --destination "..."`; put standing context and skills to consult in `wr room notes` (or `--notes` on init). Update destination changes with `wr room destination`; history is kept.
- **Resume cold.** Call `wr resume` for the map snapshot in one shot; read standing notes with `wr room notes -r <slug>` (omit text to read). Never scan `prototypes/` or dump whole docs (`wr read` auto-outlines long docs; zoom with `wr doc list`, `wr search`, `wr read --section`, and `wr links`). Track phases with `wr phase set`.
- **Reset at boundaries.** Start a fresh chat at phase or wave boundaries (~80–120k tokens or after compaction) and run `wr resume` so threads never snowball into marathons.

## 2. Chart the frontier and the fog

Grill breadth-first to surface open questions and first steps.

- **Fog of war (`wr fog`).** Unknowns go to fog (`wr fog add`), not tickets, until sharp enough to act on. `wr fog list` shows what is in the fog now; `wr fog resolve` clears an item as a ticket, decision, out of scope, or dropped.
- **Tickets (`wr ticket add`).** Ticket once sharp, even if blocked. Types: `research` (docs/code/data lookup), `prototype` (rough artifact/repro), `grilling` (live user call), `task` (other work; requires `--mode`), `impl` (build/unblocking). Type sets **AFK** (subagent alone: `research`, `impl`) or **HITL** (user speaks for themselves — never answer for them: `grilling`, `prototype`; `task` takes `--mode`); `wr ready` shows it.
- **Frontier (`wr ready`).** Wire blocking edges so `wr ready` shows open, unblocked, unclaimed tickets and their mode.
- **Out of scope (`wr out`).** Work past the destination; never graduates. Log with `wr out add --why`, review with `wr out list`, or close a ticket with `wr ticket close --out` (not as a decision).
- **Scope.** KISS and YAGNI — smallest change to reach the destination. Ticket only what was discussed; raise new ideas as questions. Every idea the user raises becomes a ticket or fog entry — nothing lives only in chat. Standing context goes in `wr room notes`; reserve `note` docs (`wr doc add --kind note`) for rare cases. Use sensible defaults (copy an existing queue, monitor, or pattern) instead of opening a grilling ticket.

## 3. Run AFK waves and close the loop

- **AFK first, and keep going.** After charting, launch every unblocked AFK ticket in parallel waves (research, exploration, impl) — many tickets per session.
- **Parent claims, parent closes.** The parent MUST claim on dispatch (`wr ticket claim`) and close with the answer/verdict (`wr ticket close`). Subagents MUST NEVER claim or close tickets; they register disk files under `prototypes/` or `artifacts/` via `wr artifact add`. Trust their 2-line stub unless verification needs a targeted `wr read`.
- **Batching and cadence.** Use `run_in_background: false` for fast explores and uniform ~1–2 min tasks to avoid wake-up churn; `run_in_background: true` for long or mixed runs. On wake-up turns, merge results and launch the next wave. Post short plain-English status on long runs.
- **Advance the frontier.** When a wave lands, close its tickets, graduate sharpened fog, and launch the next AFK wave; bring HITL questions only once the AFK frontier is clear. Never stop at a list of artifacts — end every turn with what is next (next wave or next user question). Unblock yourself first; when you must ask, ask for the exact command, env var, or URL.

## 4. Proof, not opinion

- A verdict is `WORKS` or `DOESN'T WORK`. "Unsure" means keep testing (more retries, better repro).
- Prefer, in order: local Docker repro, sandbox, production data in Datadog. Never drop an idea without a production-like test.
- Before designing anything operational, copy what the team already has (monitors, dashboards, `docs/operations/`, existing code patterns).
- For risky experiments, write cleanup steps down before running them.

## 5. Grill, decide, and design

- **Grilling (HITL).** Pull context with `wr grill` first (includes linked decisions and sections). If forming a recommendation still needs reading multiple research docs, delegate prep to a fast subagent instead of deep-reading in the parent. Open with a plain-English recap of where we are. Ask one question at a time, recommendation first, with concrete numbers — never answer a request for numbers with more questions. When re-asking, repeat only the question.
- **Decisions.** Never lock a decision alone; if unsure whether the user decided, ask. When a ticket's answer is a decision, use `wr ticket close --decide "<summary>"` in one step (not `close` + `wr decide`); otherwise `wr decide` (`D#`). Replace older calls with `wr supersede` rather than overwriting history; update or close tickets a decision invalidates.
- **Design rooms.** Store design chapters, style contracts, and specs as `design` docs (`wr doc add`) instead of parallel files, and verify evidence chains across decisions, research, and tickets with `wr links`.

## 6. End of the map and hand off

When nothing is left to decide and the way is clear:

1. Run `to-spec`, store the spec as a `design` doc via `wr doc add`, and export `DESIGN.md` via `wr export`.
2. Write real `impl` tickets in `wr`: clear acceptance criteria, self-contained for a fresh agent. Do not plan commits (`commit-story` shapes them once validated). Validation and rollout are steps inside a ticket, never tickets of their own.
3. One MR = one ticket. If the work fits in one MR, write one ticket, not several.
4. Commits carry product code only; `.war-rooms/` stays out of the MR.
5. Hand each ticket to `implement-pr-and-autopilot` only when the user says go.
6. MUST NEVER merge or enable auto-merge — the user merges.

## Subagent brief

Fresh subagents do not inherit this skill or your shell env:

```text
Room: -r <slug>
Ticket: <ticket-id>
Do not read the war-room skill. This brief and `wr <cmd> --help` are all you need.
Scope: <repo/dir/files>
Question: <one focused question>
Output shape: <table / verdict / prototype / patch>
Save findings via `wr doc add`/`update` (or `wr artifact add` for files) using `-r <slug>`. Run `wr <cmd> --help` for flags.
Do not claim or close tickets.
Return ONLY a 2-line stub:
  Line 1: what changed + verdict (WORKS / DOESN'T WORK if tested)
  Line 2: `wr read <target> -r <slug>` pointer
Do NOT merge. Do not enable auto-merge. The user merges.
```
