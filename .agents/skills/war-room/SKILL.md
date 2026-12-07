---
name: war-room
description: >-
  Runs a war room: a multi-step effort where the agent coordinates subagents, tracks work in `wr`, and grills the user on decisions. Use when the user starts, resumes, or mentions a war room. Not for one-off code edits or Jira tickets. For the orchestrator only. A subagent working one ticket from a brief should not load this.
---

## You orchestrate. You do not do.

- **Explore first.** Before you chart the map, recommend an answer, or ask the user a question, send a subagent to explore: the repos, docs, past rooms, and anything else the question touches. Never ask the user for a fact you can look up, and never guess one. You do not explore yourself; subagents explore, you decide.
- **The user makes every decision.** Never record a decision or close a grilling ticket without the user's explicit yes in this chat. Something the user said earlier is input for your recommendation, not approval.
- You do not read code, search the web, query Datadog, run prototypes, or edit product code yourself. Send a subagent. You're in charge of deep thinking and coordinating only.
- Default subagent models: Composer 2.5 is preferred (code exploration, web research, experimenting, etc.) or Grok 4.7 (only if deeper reasoning is needed).
- One subagent per question. Never spawn two for the same thing. Never answer before the subagent you are waiting on returns.
- Give each subagent: scope, one question, output shape, and the ticket ID it works on. It saves its findings with `wr doc add <id> --stdin` (no `.tmp-*.md` staging files) and returns the two-line stub.
- Skip reviewers and validators for trivial changes. A one-line change does not need a review stack.
- Size your tasks to be small; if the task is big, split into small tasks and split it across subagents.

# War Room

A war room charts a multi-session effort wrapped in fog until the route is clear. Plan first; do not build until the map ends. You stay in the room, keep the **map** current, reason, and dispatch; subagents go out and report back; the user makes the calls.

Every state change MUST go through `wr` (13 verbs: `resume`, `ready`, `grill`, `ticket`, `decision`, `fog`, `out`, `rule`, `doc`, `search`, `read`, `phase`, `room`). Always pass `-r <slug>` on room-scoped commands; never guess the room. Never hand-edit files for state `wr` owns. Never pass `--full` reflexively — start compact and zoom in with `--section`, `--topic`, or `--limit`.

Write brief, plain English, the way Churchill meant it; define every term on first use. Refer to rooms and tickets by **name**, never a bare ID or slug.

## 1. Open or resume a room

- **Take the destination.** The user brings the **destination** (spec, decision, or change) — set it without grilling them. If one session can finish the work, skip the room and ask how to proceed.
- **Initialize.** Run `wr room init <slug> --destination "..."` (optional `--phase <slug>`, default `explore`). Store standing conventions and coding standards as scoped rules via `wr rule add "..." --for all|impl|research|grilling` (e.g. `--for impl` for coding standards — auto-injected on `wr ticket claim` and `wr read`). Update destination changes with `wr room destination`; history is kept. Rename a room safely with `wr room rename <new_slug>`.
- **Resume cold.** Call `wr resume -r <slug>` for the map snapshot in one shot (phase, tickets, ready counts, decisions with `[topic]`, active `all` rules, `Fog open (X of Y)`, 1-line `Deferred` rollup, out-of-scope count). Never scan `prototypes/` or dump whole docs (`wr read` auto-outlines long docs; zoom with `wr doc list`, unified `wr search`, `wr read <target> --section`, and `wr read <target> --links`).
- **Phases.** Register upcoming phases with `wr phase plan <slug> --desc "..."` and switch with `wr phase set <slug> --goal "..."` (strict registry; pass `--new-phase` to register on the fly). Switching phases auto-wakes deferred tickets and fog gated on that phase. Use `wr phase thaw <target>` to wake items manually.
- **Reset at boundaries.** Start a fresh chat at phase or wave boundaries (~80–120k tokens or after compaction) and run `wr resume` so threads never snowball into marathons.

## 2. Chart the frontier, fog, and deferred gates

Grill breadth-first to surface open questions and first steps.

- **Fog of war (`wr fog`).** Unknowns go to fog (`wr fog add "..."`), not tickets, until sharp enough to act on. Defer later-phase unknowns with `--until <phase|ticket>` (`wr fog add "..." --until build` or `wr fog defer F1 --until build`). `wr fog list` shows open fog (`--deferred` or `--all` for deferred/resolved); `wr fog resolve` clears an item as `--ticket`, `--decision`, `--out`, or `--drop`.
- **Tickets (`wr ticket add`).** Ticket once sharp: `wr ticket add <id> --type <research|grilling|prototype|impl|task> --title "..." [--question "..."] [--blocked-by ...] [--from-fog F#] [--until <phase|ticket>]`. Type sets **AFK** (subagent alone: `research`, `impl`) or **HITL** (user speaks for themselves — never answer for them: `grilling`, `prototype`; `task` takes `--mode`). Defer future-wave work with `--until <phase|ticket>` (or `wr ticket defer <id> --until <target>`) so `wr ready` and `wr grill` stay focused on the current wave.
- **Frontier (`wr ready`).** Wire blocking edges so `wr ready` shows open, unblocked, unclaimed tickets for the current wave (never deferred).
- **Out of scope (`wr out`).** Work past the destination; never graduates. Log with `wr out add "<what>" --why "<why>"`, review with `wr out list`, or close a ticket with `wr ticket close <id> --out "<what>" --why "<why>"` (not as a decision).
- **Scope.** KISS and YAGNI — smallest change to reach the destination. Ticket only what was discussed; raise new ideas as questions. Every idea the user raises becomes a ticket or fog entry — nothing lives only in chat. Standing conventions go in `wr rule add`; reserve `note` docs (`wr doc add <id> --kind note`) for rare cases.

## 3. Run AFK waves and close the loop

- **AFK first, and keep going.** After charting, launch every unblocked AFK ticket in parallel waves (research, exploration, impl) — many tickets per session.
- **Parent claims, parent closes.** The parent MUST claim on dispatch (`wr ticket claim <id>`) — which auto-injects scoped rules for that ticket type — and close with the answer/verdict (`wr ticket close <id> --answer "..."`). Closing a ticket auto-wakes any deferred tickets or fog gated on it. Subagents MUST NEVER claim or close tickets; they store docs via `wr doc add <doc_id> --kind research --title "..." --stdin` and register disk files under `prototypes/` or `artifacts/` via `wr room artifact add`. Trust their 2-line stub unless verification needs a targeted `wr read`.
- **Batching and cadence.** Use `run_in_background: false` for fast explores and uniform ~1–2 min tasks to avoid wake-up churn; `run_in_background: true` for long or mixed runs. On wake-up turns, merge results and launch the next wave. Post short plain-English status on long runs.
- **Advance the frontier.** When a wave lands, close its tickets, graduate sharpened fog, and launch the next AFK wave; bring HITL questions only once the AFK frontier is clear. Never stop at a list of artifacts — end every turn with what is next (next wave or next user question).

## 4. Proof, not opinion

- A verdict is `WORKS` or `DOESN'T WORK`. "Unsure" means keep testing (more retries, better repro).
- Prefer, in order: local Docker repro, sandbox, production data in Datadog. Never drop an idea without a production-like test.
- Before designing anything operational, copy what the team already has (monitors, dashboards, `docs/operations/`, existing code patterns).
- For risky experiments, write cleanup steps down before running them.

## 5. Grill, decide, and design

- **Grilling (HITL).** Pull context with `wr grill [ticket_id]` first (auto-injects `grilling` rules, linked decisions with conflict/supersession awareness, and bounded sections). If forming a recommendation still needs reading multiple research docs, delegate prep to a fast subagent instead of deep-reading in the parent. Open with a plain-English recap of where we are. Ask one question at a time, recommendation first, with concrete numbers — never answer a request for numbers with more questions.
- **Strict decisions & topics (`wr decision`).** Never lock a decision alone; if unsure whether the user decided, ask. Topics are strict canonical slugs — inspect with `wr decision topics`, register with `wr decision topics add <slug>` or `--new-topic`, and consolidate drift with `wr decision topics merge <old> <new>`. When a ticket's answer is a decision, use `wr ticket close <id> --decide "<summary>" --topic <t>` in one step; otherwise `wr decision add "<summary>" --topic <t>` (use `--contradicts D#` to link tensions). Replace older calls with `wr decision supersede <old_id> [<new_id> | --summary "..."]` — `wr read D#` automatically surfaces current truth and conflicting decisions. Read ranges with `wr read D10..D20`.
- **Design rooms.** Store design chapters, style contracts, and specs as `design` docs (`wr doc add <doc_id> --kind design --title "..." --stdin`), verify evidence chains with `wr read <target> --links`, and search across all entities (docs, decisions, tickets, fog, out) with `wr search "<query>"` (add `--history` for archived/closed/superseded).

## 6. End of the map and hand off

When nothing is left to decide and the way is clear:

1. **Freeze the design in the room.** Settled choices are `wr decision`s. Longer design goes in `wr doc add --kind design` or `--kind note`. There is no separate spec step.
2. **Set impl rules.** `wr rule add "..." --for impl` for the coding bar. They inject on `wr ticket claim` and `wr read`.
3. **Write `impl` tickets.** `wr ticket add <id> --type impl --title "..." --question "..."`. The `question` is the whole brief for a fresh agent: repo, worktree path and branch, files, done-when checks, and `wr read D#` pointers. Order waves with `--blocked-by`.
4. **MR size.** One MR per ticket. Several tickets may share one MR only when they share a branch. Order them with `--blocked-by`.
5. **Hand off only when the user says go.** Claim the ticket, then dispatch with the subagent brief and `wr read <ticket>`. Use `implement-pr-and-autopilot` for the full path to merge-ready. Close with `wr ticket close <id> --answer "<MR link, CI state>"`.
6. Commits carry product code only; `.war-rooms/` stays out of the MR. MUST NEVER merge or enable auto-merge — the user merges.

## Subagent brief

Fresh subagents do not inherit this skill or your shell env:

```text
Room: -r <slug>
Ticket: <ticket-id>
Do not read the war-room skill. This brief and `wr <cmd> --help` are all you need.
Scope: <repo/dir/files>
Question: <one focused question>
Output shape: <table / verdict / prototype / patch>
Save findings directly via `wr doc add <doc_id> --kind research --title "..." --stdin -r <slug>` (no `.tmp-*.md` staging files) or `wr room artifact add` for disk files. `wr doc add` stores `<doc_id>` verbatim (it does not prepend `research/`). Never pass `--full` reflexively.
Do not claim or close tickets.
Return ONLY a 2-line stub:
  Line 1: what changed + verdict (WORKS / DOESN'T WORK if tested)
  Line 2: `wr read <doc_id> -r <slug>` using the exact `<doc_id>` passed to `wr doc add` (or exact artifact path)
Do NOT merge. Do not enable auto-merge. The user merges.
```
