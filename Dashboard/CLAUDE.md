# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# ShiftMate Evaluation Dashboard

Control tower for the DOOMFORGE Challenge 01 (Godavari Freight, "The Night Shift Forgets").
The dashboard sits on top of every memory architecture (A, B, C, plus the two baselines). It replays the
night shift, sends events and questions to the architecture under test at their timestamps, records every
answer, handles supervisor escalations, and scores the run against the answer key.

## Status

Setup (M0) and modules D1 to D7 (clock, dispatcher and mock architecture, registry, answer recorder, token and
budget meter, supervisor panel, evaluator) are built and have passed review; checkpoints 4 and 5 pass. The last
small change to `backend/evaluator/values.py` has passed its evaluator tests but has not been reviewed, and the
full suite was not completed after it. The D8 UI shell has passed review, with deferred bugs. The D8 results view,
D9 and the baselines are not implemented, so checkpoint 6 is not signed off and reports are read from the run
folder. D5 reads the tokenizer from the local Ollama `llama3.2:3b` model, and no run starts without it.
Everything has been tested against the mock only. See `docs/progress.md`.

After a run ends normally the backend scores it and writes `report.json`, `report.md` and `judge_audit.csv` to the
run folder. To score again or compare runs: `.\.venv\Scripts\python.exe -m backend.evaluator <run_id> [...]`.

## Commands

Run from the repo root in PowerShell. Activating the venv is not needed.

| Task | Command |
|---|---|
| Create the venv | `py -3.12 -m venv .venv` |
| Install dependencies | `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` |
| Run all tests | `.\.venv\Scripts\python.exe -m pytest` |
| Run one test | `.\.venv\Scripts\python.exe -m pytest tests/<file>.py::<test_name>` |
| Skip the slow tests (two 72 s shifts, a 30 s delay) | `.\.venv\Scripts\python.exe -m pytest -m "not slow"` |
| Dev server (port 8000) | `.\.venv\Scripts\python.exe -m uvicorn backend.api:app --port 8000 --timeout-graceful-shutdown 2` |
| Mock architecture (port 8100) | `.\.venv\Scripts\python.exe -m backend.mock_arch` (delay, failure and `--escalate-question N` options: `--help`) |

To try a replay, run the backend, the mock architecture and the frontend dev server together, then pick the mock
on the page. Each run writes `runs/<run_id>/sent.ndjson` (and `send_errors.ndjson` if a send fails),
`answers.ndjson` and `contexts.ndjson`, plus `answer_problems.ndjson` (invalid or noted answers) and
`escalation_requests.ndjson` (escalation objects as returned), `escalations.ndjson` (replies and unanswered cards)
and `budget_violations.ndjson` when there is something to put in them. Every run also has `settings.json`, which
holds `pause_on_escalation` until D9 writes `meta.json`.

The backend reads the architectures from `config.yaml` at start-up; set `SHIFTMATE_CONFIG` to use another file.
Besides `name`, `base_url` and `type` (`arch` or `baseline`), an entry may have `label` and `mock: true`. The
`mock` entry (`http://127.0.0.1:8100`) is for `backend/mock_arch.py`; a mock answering under an entry without
`mock: true` is reported down. To put a mock on another port, add another `mock: true` entry or edit that one.
`localhost` in a `base_url` is rewritten to `127.0.0.1` (on Windows it added about 260 ms per connection).

Use `python -m <tool>`, not the launcher in `.venv\Scripts`: on this machine a Windows Application Control policy
blocks `pytest.exe`, so plain `pytest` fails even with the venv activated.

Frontend commands, run from `frontend/`:

| Task | Command |
|---|---|
| Install dependencies | `npm install` |
| Type-check and build (to `frontend/dist/`) | `npm run build` |
| Dev server (http://127.0.0.1:5173) | `npm run dev` |

The dev server proxies `/api` to `http://127.0.0.1:8000`; set `SHIFTMATE_API_URL` to change it.

The page reads `data/` only through `frontend/build/shiftData.ts`, which names the three allowed files and fails
the build if the answer key is referenced.

No lint command or frontend test command exists yet, and no linter is chosen. Add them here when they exist.

## Golden rules

1. **Send by timestamp, never wait for an ack.** Events and questions go out when the simulation clock reaches
   their timestamp, exactly as they would arrive in a real shift. A slow architecture answers from older memory;
   that is its problem, not the dashboard's.
2. **The answer key never leaves the evaluator.** Only module D7 reads `answer_key.ndjson`. Nothing derived from
   it is ever sent to an architecture.
3. **The dashboard measures, architectures report.** Token counts are computed by the dashboard from the text the
   architecture returns, not taken from the architecture's own numbers.
4. **One architecture per scored run.** Running A, B and C at the same time on one laptop shares the GPU and
   distorts latency. Parallel runs are allowed only for demos and must be labelled `demo` in the run record.
5. **Deterministic.** Same dataset + same speed + same architecture build = same send order for dataset items.
   Ties on timestamp: events before questions, then file order. Supervisor replies arrive when a human sends
   them, so they are outside this guarantee.
6. **Free tools only.** No paid APIs or services.

## Inputs (folder `data/`)

| File | Content | Who reads it |
|---|---|---|
| `shift_events.ndjson` | 120 events: `{author, timestamp, text}` | D2 |
| `employee_questions.ndjson` | 20 questions: `{author, timestamp, text}` | D2 |
| `seed.sql` | `employees` (name → role, warehouse) and `price_list` | architectures, D6 |
| `answer_key.ndjson` | expected answer, `expected_action`, type, trap tags per question | D7 only |

`question_no` is the 1-based line number in `employee_questions.ndjson`. `answer_key.ndjson` is matched on the
same number.

`data/answer_key.ndjson` is deliberately not tracked by git (it is listed in `.gitignore`). A clone does not
contain it, so it must be backed up or shared separately.

The shift runs from 2026-12-03T21:00:00 to 2026-12-04T09:00:00 across four warehouses
(WH-CHN-01, WH-MDU-02, WH-CBE-03, WH-TRY-04). Authors carry no role in the text; roles come from `seed.sql`.

## Stack

- Backend: Python 3.12, FastAPI, asyncio, httpx, Pydantic v2, SQLite for run metadata.
- Frontend: React + Vite + Tailwind. One page, server-sent events (SSE) for live updates.
- Fixed answering model: Ollama `llama3.2:3b`, used by every architecture and baseline.
- Token counting: the fixed answering model's tokenizer (configurable in `config.yaml`).
- Judge: Ollama, `qwen2.5:7b-instruct` (or `llama3.1:8b`) at temperature 0. Never Llama 3.2 3B, which
  architecture C uses.
- Tests: pytest.

## Repo layout

This folder is the project root; do not create a nested `dashboard/` folder. The git repository root is the
parent folder `ShiftMate/`.

```
./
  backend/
    clock.py          # D1
    dispatcher.py     # D2
    registry.py       # D3
    recorder.py       # D4
    tokens.py         # D5
    supervisor.py     # D6
    evaluator/        # D7: judge.py, metrics.py, report.py
    runs.py           # D9
    api.py            # FastAPI app, SSE stream
  frontend/           # D8
  config.yaml
  data/
  docs/               # ui-rules.md
  runs/               # one folder per run_id
  tests/
```

## Architecture contract

Every architecture (A, B, C, full-history baseline, sliding-window baseline) is a separate process with this
HTTP API. The dashboard is the only client.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"name", "version", "ready": true}` |
| POST | `/reset` | `{"run_id"}` | `{"ok": true}`; clears memory, loads `seed.sql` |
| POST | `/event` | `{"seq", "author", "timestamp", "text"}` | `{"ok": true}` (fire and forget) |
| POST | `/question` | `{"question_no", "author", "timestamp", "text"}` | answer object below |

Answer object:

```json
{
  "question_no": 7,
  "status": "answered",
  "answer": "No. ORD404 is cancelled.",
  "escalation": null,
  "context_text": "<exact text sent to the fixed answering model>",
  "recall_texts": ["<recall result 1>", "<recall result 2>"],
  "last_event_seq": 63,
  "build_ms": 41.2,
  "model_ms": 812.5
}
```

- `status` is `answered`, `clarify` (the answer is a question back to the employee), `not_found` (memory holds
  nothing that answers it) or `escalated`.
- If `status` is `escalated`, `escalation` is `{"reason", "competing_values": [...], "evidence": [...]}`.
- `last_event_seq` is the highest event `seq` the architecture had stored when it built the context. It lets the
  report separate a slow architecture from a bad memory.
- `build_ms` is context-construction time only (limit 2,000 ms); `model_ms` is the fixed model call. Both are
  self-reported by the architecture, the one exception to rule 3. The dashboard also measures `round_trip_ms`
  itself.
- `seq` is assigned at send time, in send order, to every event including supervisor replies.

## Modules

### D1 · Simulation clock (`clock.py`)
- Simulated time starts at 21:00, the shift start (2026-12-03T21:00:00), not at the first timestamp in the data
  (21:05), and ends at 09:00.
- `real_delay = simulated_gap / speed`. Speeds: 1×, 10×, 60×, 120×, 600×, and `max` (no waiting).
- Controls: play, pause, resume, change speed while running, reset.
- Publishes the current simulated time on the SSE stream once per real second.
- Done when: a test at 600× releases every item within 50 ms of its scheduled real time.

### D2 · Dispatcher (`dispatcher.py`)
- Merges events and questions into one timeline (rule 5 above). Assigns each event the next `seq` as it is sent;
  injected supervisor replies take the next number in the same counter.
- At each item's time: events go to `/event`, questions to `/question`, each as its own async task. A question
  in flight never blocks later events.
- Logs every send to `runs/<run_id>/sent.ndjson`: `{seq or question_no, kind, sim_time, real_sent_at}`.
- At 09:00, waits until every question has an answer or has timed out before the run ends and D7 starts. Open
  escalation cards do not delay this.
- Done when: send order of dataset items in `sent.ndjson` matches the timeline exactly, and a 30 s artificial delay on one
  question does not delay any later event.

### D3 · Architecture registry (`registry.py`)
- Reads `config.yaml`: name, base URL and type (`arch` or `baseline`) for each architecture.
- Health check before a run; refuses to start if `/health` fails or `/reset` fails.
- Done when: the dashboard lists each architecture with a live or down state.

### D4 · Answer recorder (`recorder.py`)
- Appends each answer, in arrival order, to `runs/<run_id>/answers.ndjson` with:
  `run_id, architecture, question_no, sent_sim_time, received_real_at, status, answer, escalated,
  last_event_seq, context_tokens, recall_calls, recall_tokens, build_ms, model_ms, round_trip_ms, timeout`.
- Timeout per question: 60 s real time; a timeout is recorded as a wrong answer with `timeout: true`.
- Also keeps `context_text` and `recall_texts` in `runs/<run_id>/contexts.ndjson` for inspection.
- Done when: every question in the run has exactly one line, even on timeout.

### D5 · Token and budget meter (`tokens.py`)
- `context_tokens` = tokens in `context_text`; `recall_tokens` = sum over `recall_texts`;
  `recall_calls` = `len(recall_texts)`.
- Flags a budget violation when context > 6,000, recall calls > 2, recall tokens > 1,500 or build_ms > 2,000.
- Done when: unit tests with known strings match the tokenizer's own count.

### D6 · Supervisor panel (`supervisor.py` + frontend panel)
- A small fixed area on the page. Each escalated question appears as a card: warehouse, author, question,
  reason, competing values with their evidence.
- A card stays until the supervisor replies. It never disappears on its own.
- The reply is sent to the architecture as a normal `/event` from that warehouse's supervisor (looked up in
  `seed.sql`), timestamped with the current simulated time. It is also written to
  `runs/<run_id>/escalations.ndjson` with the time it waited.
- A card still open when the run ends is written to `escalations.ndjson` with `reply: null`, `unanswered: true`
  and the time it had waited. The card stays on screen, but a later reply is not sent to the architecture.
- The clock keeps running while a card is open (default). `config.yaml` has `pause_on_escalation: false`;
  record the setting in the run report because it changes the score.
- Done when: an escalated card survives a page reload and its reply appears in `sent.ndjson` as an event.

### D7 · Evaluator (`evaluator/`)
Runs after the simulation ends. The only module that reads the answer key.
- **Judge (`judge.py`).** For each question, sends the question, the key's `expected_answer` and
  `expected_action`, and the architecture's answer and status to the judge model. Prompt asks: does the answer
  carry the same meaning and take the same action? Output must be JSON
  `{"match": true|false, "used_superseded": true|false, "reason": "..."}`. Cache by hash of the inputs.
- **Metrics (`metrics.py`).**
  - Accuracy overall, by question type, and by shift stage (questions bucketed by time: 10, 25, 50, 75, 100%
    of the shift). A stage bucket with no questions (currently 10% and 25%) is shown as "n/a" in the metrics,
    the report and the chart, never as zero; the data stays unchanged.
  - Superseded-fact rate: share of answers where `used_superseded` is true.
  - Action accuracy: did the architecture answer, ask for clarification, report "not found" or escalate as
    `expected_action` says, read from `status`. Escalation precision, recall and unnecessary-escalation rate.
  - Tokens per call: mean, p50, p95 of context tokens, recall tokens, recall calls.
  - Time per call: mean, p50, p95 of `build_ms`, `model_ms` and `round_trip_ms`, shown separately, with the first
    two labelled self-reported.
  - Lag: questions answered with `last_event_seq` lower than the last event sent before the question.
  - Budget violations and timeouts.
- **Judge audit.** Exports 20 random judgments to `runs/<run_id>/judge_audit.csv` for a human to mark; the
  report shows the agreement rate once filled.
- **Report (`report.py`).** Writes `runs/<run_id>/report.json` and `report.md`; a comparison view joins
  several runs.
- Done when: a hand-made answers file with known right and wrong answers gives the expected accuracy.

### D8 · Frontend (`frontend/`)
One screen, four areas:
1. **Top bar:** dataset, architecture picker, speed control, play/pause/reset, simulated clock.
2. **Live feed:** events and questions as they are sent; answers attached under their question with status,
   tokens and build time.
3. **Supervisor panel (D6):** small, pinned to the side, shows a count when cards are open.
4. **Results:** after the run, the comparison view. The accuracy-by-stage chart for all architectures is the
   single rich element on the page; everything else is plain tables.

### D9 · Run manager (`runs.py`)
- Creates `run_id` (`YYYYMMDD-HHMM-<arch>-<speed>`), writes `runs/<run_id>/meta.json` with dataset hash,
  architecture name and version, speed, `pause_on_escalation`, `mode` (`scored` or `demo`).
- Lists past runs and lets the user pick runs to compare.

## UI rules (unslop)

Read `docs/ui-rules.md` before any frontend work. It holds the design direction, pass rules, checklist and the
required unslop credit (Damir Sokolovsky, CC BY 4.0).

## Build order

1. D1 clock.
2. D8 UI shell: all four areas on demo data from `data/` (never the answer key). Anything not yet wired is
   labelled demo, and results stay empty rather than showing invented scores. Use the unslop defaults until the
   Android app tokens are shared. Later steps wire each feature into this shell.
3. D2 dispatcher, tested with a mock architecture that echoes back; wire the top bar controls and live feed.
4. D3 registry, D4 recorder, D5 token meter; wire the picker, answers and token counts.
5. D6 supervisor panel.
6. D7 evaluator, then D8 results view, then D9 run manager.
7. Full-history and sliding-window baselines as the first real architectures.

## Model assignment

The user has asked for this work to be delegated to subagents as follows.

| Work | Agent tool settings | Model |
|---|---|---|
| Coding: implementation, tests, fixes | `model: "sonnet"` | Sonnet 5.5 (`claude-sonnet-5-5`) |
| Review: code review and checkpoint sign-off | `model: "opus"`, `effort: "medium"` | Opus 5.5 (`claude-opus-5-5`) |

- Use a fresh agent for each, never `subagent_type: "fork"`, which ignores the model setting.
- The reviewer does not edit code. It reports findings, and a Sonnet agent fixes them.
- This covers development only. The D7 judge stays the Ollama model listed under Stack.

## Working through the build

- Build one module at a time. When a review or test finds bugs, report them and ask the user before fixing
  them. After approved fixes, have them re-reviewed.
- Ask the user before starting the next module.
- A step's checkpoint is signed off once all its modules are built.
- Keep `docs/progress.md` current after each step (done, open findings, next), so work can resume after a
  compaction or in a new session.

## Checkpoints

One checkpoint per build step. Sonnet builds the step and runs its tests, then Opus reviews it against the row
below and the modules' "Done when" lines. Do not start the next step until the review passes.

| Step | Passes when |
|---|---|
| 1 | At 600×, items release within 50 ms of schedule |
| 2 | The shell shows all four areas with demo data labelled as such and no invented scores; the checklist in `docs/ui-rules.md` passes |
| 3 | Send order of dataset items matches the timeline; a 30 s delay on one question holds up no event; the run waits at 09:00 for pending answers or timeouts; play, pause, reset and speed changes work in the UI |
| 4 | Down architectures are shown and block a run; every question has exactly one answer line with the right `question_no` and `round_trip_ms`; token counts match the tokenizer; `not_found` is accepted; answers appear under the right question |
| 5 | A card survives a reload; the reply is sent as an event with the next `seq`; a card open at run end is saved as `unanswered` and a late reply is not sent |
| 6 | A hand-made answers file gives the expected accuracy and action accuracy; nothing from the answer key reaches an architecture; run metadata is complete; two runs can be compared; the UI checklist passes on the results view |
| 7 | Both baselines complete a full run with 20 answer lines and a report |

## Known gaps in the data

- `answer_key.ndjson` has no `superseded_values` field, so the judge cannot yet tell when an answer used an old
  value. Add the earlier values for each question before trusting the superseded-fact rate.
- No question currently expects `escalate`. Add at least two conflict questions so escalation recall can be
  measured.
