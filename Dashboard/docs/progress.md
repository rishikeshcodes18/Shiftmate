# Progress

## Done
- Spec in `CLAUDE.md`, UI rules in `docs/ui-rules.md`.
- M0 project setup built and passed Opus review: `git init` (no commits), repo layout, Python 3.12 `.venv`,
  `requirements.txt`, `pytest.ini`, `config.yaml`, `.gitignore`, `tests/test_smoke.py`
  (5 tests pass with `.\.venv\Scripts\python.exe -m pytest`). No module D1-D9 is implemented.
- User-approved fixes after that review, **passed re-review**:
  - `.gitattributes` (`data/** -text`) stops line-ending conversion in `data/`.
  - `.gitignore` now covers `.env`, `.env.*`, `*.db`, `*.sqlite`, `*.sqlite3` and `data/answer_key.ndjson`.
  - Decided: the clock starts at 21:00 (shift start), not at the first data timestamp (D1 text updated).
  - Decided: a stage bucket with no questions is shown as "n/a" in metrics, report and chart; data unchanged
    (D7 text updated).

- D1 simulation clock built, **passed Opus review** (findings fixed below): `backend/clock.py`, `GET /api/stream` (SSE) in
  `backend/api.py`, `tests/test_clock.py`, `tests/test_api.py`, `slow` marker in `pytest.ini`. 38 tests pass;
  full shift at 600x measured max lateness 0.50 ms (limit 50 ms). No new dependencies.
  - At `max` speed simulated time only jumps to what is being waited for; D2 must call
    `wait_until(clock.end)` after the last item to finish the shift.
  - The API has no clock controls yet, so the dev server only streams a ready clock at 21:00.
- User-approved fixes for the D1 review findings and the `.gitignore` item, **passed re-review**. 55 tests
  pass; full shift at 600x max lateness 0.10 ms.
  - At `max` speed waits resume in time order and never jump past an earlier pending `wait_until` or `release`
    target. A release stops counting while its consuming task waits on the clock, ends, or closes it. So D2
    must close (`contextlib.aclosing`) a release it abandons, and a release loop body must not await a later
    clock target through another task.
  - The clock no longer holds an `asyncio.Event`, so it works in more than one event loop.
  - `release()` is now a plain call returning an iterator: it checks targets and notes resets when called.
  - Ctrl+C / Ctrl+Break end SSE streams, so uvicorn exits without `--timeout-graceful-shutdown`: `backend/api.py`
    wraps uvicorn's signal handlers during the app lifespan. A stop without a signal (setting
    `server.should_exit` in code, `--limit-max-requests`) or `--lifespan off` still needs the flag.
  - `.gitignore` covers SQLite side files and no longer ignores `.env.example`. New: `tests/test_shutdown.py`.
- D8 UI shell (build step 2) built, **passed Opus review**: `frontend/` (React, Vite, Tailwind, TypeScript), four
  areas on demo data from `data/`, not wired to the API. `npm run build` passes.
  - Play, pause, reset, speed, architecture picker, feed filter and the made-up escalation card change local
    page state only. Results are an empty state.
  - Tokens in `frontend/src/tokens.ts` are the unslop defaults. No unslop plugin installed, `.claude` untouched.
  - No frontend test or lint setup in the repo.
- "Shift ended" message at 09:00 added to the top bar (`TopBar.tsx`, deferred review bug 9), passed review.
- D2 dispatcher and build step 3 built, **reviewed** (see below) (checkpoint 3, and the D2 "Done when" lines):
  - `backend/dispatcher.py` (timeline, `seq`, sends, `sent.ndjson`, 60 s question timeout, wait at 09:00),
    `backend/live.py` (run controls and feed), `backend/mock_arch.py` (echo architecture, delay and failure
    options), run endpoints in `backend/api.py`, `tests/test_dispatcher.py`, `tests/test_run_api.py`.
  - Frontend: `src/live/useLiveRun.ts` replaces the demo clock; top bar and live feed follow the backend;
    `/api` is proxied in `vite.config.ts`.
  - Measured at 600x over HTTP, full shift, 1.5 s answer delay: send lateness max 1.1 to 1.4 ms, arrival at the mock
    max 24 to 28 ms (limit 50 ms). A 30 s question: later events arrived at most 15 to 30 ms late (two runs each).
  - Hooks: D3 replaces `ArchitectureProvider` / `MockProvider`; D4 adds a `DispatchObserver` through
    `observer_factories` (gets every `Send` and `QuestionOutcome`; `outcome.body` is not validated); D6 calls
    `Dispatcher.inject_event`; D9 replaces `new_run_dir`.
  - 77 tests pass (about 4 minutes); `npm run build` passes. Checked in headless Chrome against the mock.
  - Added beyond the spec: `runs/<run_id>/send_errors.ndjson`. Failed sends are never retried.

- D2 review bugs fixed (user authorised without asking), **passed re-review**:
  - HIGH: sends were lost when httpx reused a socket as uvicorn closed it (both 5 s). The dispatcher no longer
    reuses connections (`max_keepalive_connections=0`). No retries. The review reproduction lost 8 of 30; 30
    events about 5 s apart through the fixed dispatcher: 0 failed.
  - `pause` and `resume` now take the run lock, and a pause asked for during a start is applied right after
    `play`, before anything is sent. `set_speed` unchanged (it was not lost).
  - A failing observer factory or `Dispatcher` constructor now removes the new run folder and answers 500. No
    client was left open: the dispatcher creates it last.
  - Frontend: an unknown author shows as the name alone; while a start or reset is pending the top bar says
    "Starting" or "Resetting" and the run controls are disabled; other controls are queued in order.
  - 82 tests pass (about 4 minutes); `npm run build` passes; checked in headless Chrome against the mock.
  - 600x full shift over HTTP: send lateness max 0.19 to 2.4 ms. Arrival at the mock max 26 to 41 ms in 7 of 9
    runs and 97 and 108 ms in the other 2 (see open items).

- D2 **passed re-review**. Its four findings are fixed (user authorised auto-fixing), **passed re-review**:
  - The 600x test keeps send lateness max <= 50 ms as the hard limit; arrival at the mock is now p95 <= 50 ms and
    max <= 250 ms, and arrival order is printed as a count, not asserted.
  - The slow-question test allows 250 ms for later-event arrival and asserts every later event arrived before the
    slow answer returned. For that, its short case changed from a 1.5 s to a 2.5 s question.
  - `backend/dispatcher.py` imports `anyio._backends._asyncio` at module load (httpx loaded it on the first
    request, holding up the sends right after it).
  - A pause asked for while `start()` was still waiting for the run lock is no longer lost: `backend/live.py`
    counts pauses instead of keeping a flag. Regression tests in `tests/test_run_api.py`.

- D3 architecture registry built, **passed Opus review** (low findings fixed below):
  - `backend/registry.py` (config validation, `/health` states, health then `/reset` before a run) replaces
    `MockProvider`; `GET /api/architectures` lists every entry as live or down; `tests/test_registry.py`.
  - Frontend: `components/ArchitectureList.tsx`, rechecked 5 s after each round and after a start or reset; down
    entries cannot be picked and Play is disabled for one. `demo/architectures.ts` removed.
  - `config.yaml`: addresses are `127.0.0.1`, optional `label` and `mock`, new `mock` entry on port 8100.
    `SHIFTMATE_CONFIG` replaces `SHIFTMATE_MOCK_URL`.
  - `localhost` measured: about 260 ms per new connection against a server on `127.0.0.1` (about 7 ms direct).
    The registry rewrites it.
  - A mock answering under an entry without `mock: true` is reported down.
  - Checks of 1 hung and 4 absent entries during a 3 s replay at 600x: send spacing error max 19 to 24 ms (two runs; limit 50 ms).
  - 135 tests pass (`python -m pytest`, 4 min 50 s); `npm run build` passes.
  - Checked in headless Edge or Chrome against the mock: live, down, refused start, recovery, 800 px width.

- D3 low review findings fixed (user authorised auto-fixing), **passed Opus re-review**:
  - The recheck after a refused start asks `GET /api/architectures?fresh=true`, so it is not handed a round of
    checks begun before it (`backend/registry.py`, `useLiveRun.ts`).
  - A run folder is removed when `prepare` raises anything, including cancellation (`backend/live.py`).
  - The comparison table keeps the last known list while states are unknown, or says "Not known yet".
  - The private `anyio` import in `backend/dispatcher.py` is guarded and `anyio==4.16.0` is pinned.
  - The posing-mock detail is now "mock here, entry not marked mock" (two lines at 800, 1280 and 1440 px).
  - Tests: the slow-question test also holds every later send to 50 ms; a test's registry client is closed.
  - 140 tests pass; `npm run build` passes; checked in headless Edge against temporary servers.

- D4 answer recorder built, **passed Opus review** (review bugs fixed below):
  - `backend/recorder.py` (Pydantic v2 check of the answer object, `answers.ndjson`, `contexts.ndjson`),
    `tests/test_recorder.py`. The 60 s timeout stays in the dispatcher.
  - The recorder is part of every run (`backend/live.py`); the page's `answer` message is built from the recorded
    line, and the live feed shows invalid, timed-out and failed answers, notes and recall calls.
  - Invalid answer: line with `status`, `answer` and all architecture fields null, `timeout: false`; reason and raw
    object in `answer_problems.ndjson`. Types are strict. A wrong or missing `question_no` is only noted; the line
    uses the dashboard's number. `answer` may be null only when escalated.
  - Side files: `answer_problems.ndjson`, `escalation_requests.ndjson` (for D6; D6 keeps `escalations.ndjson`).
  - D5 hook: `create_app(count_tokens=...)`, a `str -> int` function; until then `context_tokens` and
    `recall_tokens` are null.
  - Limitations: an abandoned or failed run has lines only for questions that had ended; the raw text of a reply
    that is not a JSON object, or has an HTTP error status, is not kept.
  - 184 tests pass (about 5 minutes); `npm run build` passes. Headless check (built page, temporary servers, runs
    folder outside the repo): 20 of 20 answers under the right question for the echo mock and for a misbehaving
    one, no page errors, no horizontal overflow at 800 px.

- D4 review bugs fixed (user authorised auto-fixing), **passed re-review**:
  - An answers line written after a failed write is reported to the page again with `saved: true`; the replayed
    history keeps one `answer` message per question, in its first place (`backend/live.py`).
  - Waiting lines are written, or logged as never written, when a run fails as well as when it ends.
  - A write that fails part way is cut back to the earlier size before any retry (answers and side files).
  - `escalation` is checked only when `status` is `escalated`; other answers stay valid whatever it holds.
  - Regression tests in `tests/test_recorder.py`. 202 tests pass (about 5 minutes);
    `npm run build` passes. No frontend source change.

- D5 token and budget meter built, **passed Opus review** (findings fixed below):
  - `backend/tokens.py`: tokenizer of `answering_model` read from the local Ollama model file (GGUF vocabulary,
    read-only; manifest under `OLLAMA_MODELS`, `tokenizer.models_dir` or `~/.ollama/models`), encoded with
    `tiktoken==0.14.0`. Nothing downloaded or committed; no Hugging Face licence needed. Counts are of the text
    alone (no BOS, no chat template); special tokens written in it count as one.
  - The served app loads it at start-up. If it cannot be loaded, the server runs but every start (mock too) is
    refused with 503 saying why, before the architecture is reset. `create_app()` without `tokenizer` or
    `count_tokens` (tests) still records null counts.
  - Budgets (strictly over the limit): `budget_violations.ndjson` side file and lines in the live feed;
    `answers.ndjson` fields unchanged. A text that cannot be counted leaves only its own figure null, with a note.
  - `config.yaml`: `tokenizer: {models_dir: null}` replaces the Hugging Face id. `backend/mock_arch.py` has
    `--context-file` and `--recall-file`. New: `tests/test_tokens.py`.
  - Checked against Ollama 0.40.16: token ids identical to its runner's `/tokenize` on 6,222 strings and on all
    286,719 code points assigned in Unicode 15.0; `prompt_eval_count` = count + 1 on 111 texts, each sent twice.
  - 600x full shift counting about 6,000 context and 1,484 recall tokens per answer: send lateness max 0.62 ms,
    one count at most 4 ms.
  - 234 tests pass (about 6 minutes), none skipped on this machine; `npm run build` passes. Headless Edge check of
    the served app and built page against the mock on temporary ports: 20 answers with tokens and violations, no
    page errors, no horizontal overflow at 800 and 1440 px.

- Four D5 review findings fixed (user approved), **passed Opus re-review**:
  - A text that cannot be counted now breaks its budget: `budget_violations.ndjson` holds `value: null` and a
    `reason`; the live feed says it could not be counted.
  - `test_counts_match_ollama_on_varied_texts` skips without the local model.
  - Answers with more than 50,000 characters of context and recall text are counted in a worker thread
    (`backend/recorder.py`). New async `DispatchObserver.drain()`, awaited before a run is ended, failed or
    abandoned. One 8 MB reply: worst event loop gap 446 ms counting on the loop, 34 ms off it (2 MB: 143, 11).
  - Build time has one format in the live feed (up to three decimals).
- D6 supervisor panel built (build step 5), **passed Opus review** (review bugs fixed below):
  - `backend/supervisor.py` (cards, supervisors from `seed.sql`, replies through `Dispatcher.inject_event`,
    `escalations.ndjson`, `pause_on_escalation`), `POST /api/run/escalations/{question_no}/reply`, stream message
    `escalation`, `runs/<run_id>/settings.json`, new `DispatchObserver.on_event_delivered`.
  - A run needs a readable `data/seed.sql` (500 before the architecture is reset otherwise).
  - `backend/mock_arch.py --escalate-question N` (made-up, says MOCK). `/received` now also lists what was sent.
  - Frontend: real cards in `SupervisorPanel.tsx`, pinned in a 320 px right column from 1024 px up; below that
    the panel follows the feed. The made-up demo card is gone. Unknown author separator fixed.
  - 282 tests pass (6 min 22 s), none skipped on this machine; `npm run build` passes; headless Edge check against
    the mock at 1440, 1024 and 800 px: no page errors, no horizontal overflow.
  - 600x full shift: send lateness max 0.45 ms, arrival at the mock max 26 ms.
  - Choices made, for the user to confirm: a reply that is not delivered reopens its card (no automatic retry);
    with several active supervisors the reply must name one; with `pause_on_escalation: true` the clock resumes
    when no answerable card is open, Play overrides the hold until the next card, and a card nobody can answer
    does not pause; a reset or shutdown writes open cards as unanswered (`ended: run_abandoned`).
  - Limitations: cards live in the backend's memory, so a server restart clears the page (the lines are written
    first on a clean stop; a killed process writes none). At `max` speed answers mostly arrive after 09:00, so
    replies are practically impossible and the pause setting depends on timing. On narrow screens the open count
    is not pinned. Competing values and evidence are listed separately (the contract does not pair them).
    JSON parsing of a reply and the write to `contexts.ndjson` still run on the event loop.

- D6 review bugs fixed (user authorised), **passed re-review**:
  - A card's `raised_sim_time`, supervisors and waits date from when the answer arrived, not from when a large one
    had been counted; with `pause_on_escalation` the clock is held from the arrival too. `Recorded` carries
    `arrived_sim` and `arrived_perf`; `Recorder` takes `sim_now` and `on_escalated`. `answers.ndjson` unchanged.
  - Pause then Play over a hold now sets `clock_released_by_operator`.
  - A 422 on a reply shows the messages of FastAPI's `detail` list on the card.
  - After a reply is taken, the form stays busy until the card changes, for at most 5 s.
  - Card padding is 20 px.
  - The flaky `round_trip_ms` floor in `tests/test_recorder.py` is 2950 (Windows timer resolution); the
    dispatcher is unchanged.
  - 291 tests pass (6 min 26 s); `npm run build` passes. Headless Edge check against the mock on temporary ports:
    card padding 20 px and no horizontal overflow at 1440, 1024 and 800 px; the 422 list, the busy form and its
    5 s release behaved as above; no page errors.

- Three small bugs fixed (user authorised), **to be re-checked in the D7 review**:
  - A refused run control with FastAPI's `detail` list (422) no longer blanks the page: `send` in
    `useLiveRun.ts` uses `detailText`.
  - The desk is told of a recorded answer even if telling the page raises, so a pause hold is not orphaned
    (`backend/live.py`).
  - Play pressed while an escalated answer is still being counted now covers its hold even if it arrived during an
    operator's pause: the card does not pause the clock again and records `clock_released_by_operator`
    (`backend/supervisor.py`).
  - Two regression tests in `tests/test_supervisor.py`; the frontend fix has none (no frontend test setup).
  - 293 tests pass (6 min 27 s); `npm run build` passes.

- D7 evaluator built, **not yet reviewed** (checkpoint 6 also needs D8 results and D9):
  - `backend/evaluator/` (`loader.py` is the only reader of the key; `judge.py`, `metrics.py`, `audit.py`,
    `report.py`, `runner.py`, `__main__.py`), `tests/test_evaluator.py`.
  - The served app evaluates a run that ends normally, in its own thread; `start` is refused (409) until it is
    over. `create_app()` evaluates only if given an `evaluator`. Shutdown cancels it.
  - CLI: `python -m backend.evaluator <run_id> [...]`; exit 0 all judged, 1 a run failed, 2 some unjudged.
  - Run folder gains `target.json` (architecture, label, type, mock; for D9's meta.json), `report.json`,
    `report.md`, `judge_audit.csv`; `runs/` gains `judge_cache.ndjson` and `comparison-<time>.json/.md`.
  - 355 tests pass (8 min 6 s), none skipped on this machine. No frontend change.
  - Full 600x shift through the served app against the mock: report 18.5 s after the run ended, 20 of 20
    judged, correctly 0 accuracy. Real judge on the real key: expected answers as answers 20 of 20 match; another
    question's expected answer 0 of 20. Stop during judging: server exited in 0.19 s, model unloaded.
  - Limitations: the CLI judge does not block a run in a running server (nor the reverse); reports and the cache
    hold key-derived text on disk under `runs/`.

- D7 review findings fixed (user asked for D7 bugs to be fixed), **not yet re-reviewed**:
  - Escalated answers: the judge gets the escalation's reason, competing values and evidence (from
    `escalation_requests.ndjson`) as untrusted data, with its own system prompt; other answers keep the old
    prompt. They are in the cache hash (`PROMPT_VERSION` `d7-2`) and in a new `escalation` column of
    `judge_audit.csv`. An escalated answer with no escalation on record stays unjudged.
  - An answer whose own size makes the prompt too long counts as wrong ("too long to judge"), listed in the
    report. If the question and reference leave an answer under 4,000 bytes, it stays unjudged instead.
  - Correct now means judge match and the expected action. `report.md` lists matches with another action.
  - Llama 3.2 3B/1B is refused in more spellings (`hf.co/...` names among them).
  - No `.tmp` file is left when replacing a report or audit file fails; a run id given twice writes no comparison.
  - `last_event_seq` above every event sent before the answer arrived is listed as "ahead of what was sent".
  - The run state and stream carry `evaluation` (`run_id`; `judging`, `report_written` or `failed`), nothing else.
    The top bar shows it in the clock's status line (run id on hover). Page subtitle copy updated.
  - Judge time limit: first call `judge.timeout_s` (180 s), later ones at most 90 s. A hung Ollama holds new
    runs up for at most 6 minutes (was 9), 4.5 once it has replied.
  - 387 tests pass (293 outside the evaluator in 6 min 26 s, 94 evaluator tests in 45 s, run as two commands),
    none skipped on this machine; `npm run build` passes. Headless Edge check (temporary ports, made-up key, stub
    judge): the three states show, header height unchanged at 1440, 1280, 1024 and 800 px, no horizontal
    overflow, no page errors.
  - Real `qwen2.5:7b-instruct` on 39 synthetic escalations: correct ones match, wrong, invented or missing values
    do not (prompt tuned on 28 of them; the 11 written afterwards all came out as expected). Earlier wordings
    accepted placeholder values with text claiming they match ("the first value"); the final one rejects those
    tried, which is no guarantee, so check escalations in the judge audit.
  - Not re-run: the real judge on the real key (the prompt for non-escalated answers is unchanged; the key has no
    escalation question).

- Four D7 re-review findings fixed (user asked for D7 bugs to be fixed), **not yet re-reviewed**:
  - A key entry that expects `escalate` may list `conflict_values` (texts or numbers). Each must be written in one
    of the escalation's competing values, checked without the model (new `backend/evaluator/values.py`), or the
    verdict is no match; `report.md` and `report.json` list those questions. The model is not shown the list and
    its own verdict is what is cached. Without the list the report warns that the content is graded by the model
    alone. Write each value as short as possible: a quantity or price as the bare number, an ID or name as it is,
    a place as "dock 3". Number words and other spellings do not count.
  - The escalation prompt says that naming only a value's source states no value. This helps but is not reliable:
    the real judge still credits some such placeholders, so give every escalate entry `conflict_values`.
  - A verdict needs a non-blank reason (`minLength` in the reply format, and checked on parsing).
  - An answer too long to judge is recorded as such also when the judge is unavailable.
  - A `llama3.2` model whose tag names no size other than 1B or 3B is refused (`llama3.2:q4_K_M`, `:text`).
  - `PROMPT_VERSION` is `d7-3`.
  - Real `qwen2.5:7b-instruct` on 76 synthetic cases: 74 as expected (was 73), 0 blank reasons (was 21), none
    unjudged; the 2 others are source-only placeholders, both refused by the check when the values are listed. The
    check over the 72 synthetic escalations expected to escalate: all 49 non-matches refused, 22 of 23 matches
    kept (the lost one wrote the numbers as words). Real key: expected answers 20 of 20 match, another question's
    0 of 20, no blank reason.
  - 471 tests pass in one run (8 min 18 s; 178 of them in `tests/test_evaluator.py`), none skipped on this
    machine. No frontend change, so `npm run build` was not re-run. `data/` unchanged.

- Four small low D7 findings fixed (user asked for D7 bugs to be fixed), **not yet reviewed**:
  - `values.py`: each competing value must hold one value; ranges, pairs run together ("40-45", "20/25") and "x20"
    are documented as not read (not guessed at, to keep the refusals of dates and IDs).
  - `values.py`: ".5" and "1,5" no longer state 5. A leading point is read as "0." (so ".5" and "0.5" are the same
    value), except after a letter or another point ("no.5" still states 5). A number directly after digit-comma is
    refused, so "12,41" no longer states 41 (it did, as a list); "12, 41" and western or Indian grouping still work.
  - `values.py` docstring: a dock is written as the data gives it ("D2"). This replaces the "dock 3" advice above.
  - CLI exit status: 3 when all runs were evaluated and judged but one is incomplete. Precedence 1, 2, 3, then 0.
    The existing CLI test's run lacked an answers line for question 8, so it was given one.
  - 498 tests pass in one run (7 min 23 s; 27 new, all in `tests/test_evaluator.py`), none skipped on this
    machine. No frontend change, so `npm run build` was not re-run. `data/` unchanged.
  - Review follow-up, **not yet reviewed**: a number written directly before comma-digit is now refused too
    ("41,5", "41,00", "12,345,6"), and the `values.py` docstring lists the range forms refused and notes that
    "40..45", "40~45", "40 - 45" and "1..5" are not detected. `tests/test_evaluator.py` only: 231 pass.

## Notes for later modules
- D7: a budget violation may have `value: null`; read `budget_violations.ndjson`, as recomputing from
  `answers.ndjson` misses uncounted texts. In `escalations.ndjson` the last line of a question is its outcome.
- D7: injected replies take a `seq`, so later dataset events are numbered higher than their line numbers.
- D9: move `pause_on_escalation` from `settings.json` into `meta.json`; a line with
  `clock_released_by_operator: true` means Play was pressed over a hold.
- D9: record the tokenizer's model file (`OllamaTokenizer.path`, whose name is its digest) in `meta.json`.
- D7: report budget violations from the run's `budget_violations.ndjson`, or recompute with
  `backend.tokens.budget_violations`.
- D7: a line with `status: null` is a wrong answer (timeout, send error or invalid).

## Open items
- Without connection reuse, arrival lateness at the mock at 600x sometimes exceeds 50 ms (2 of 9 full-shift
  runs, 97 and 108 ms); the tests now allow for this (see above). Send lateness is not affected.
  Garbage-collection pauses of 25 to 31 ms were seen in both processes, more often with a connection per
  request; they do not fully account for the 100 ms cases (cause not proven). Alternative if this matters:
  `keepalive_expiry=1.0` with reuse (5 of 5 runs max 12 to 37 ms; still loses sends against a server whose
  idle timeout is about 1 s or less).
- Arrival order over HTTP is not guaranteed (see the `backend/dispatcher.py` docstring): at `max` speed
  about 40% of adjacent event pairs reached the mock out of order (45 and 50 of 119); at 600x they arrived in order. After
  connection reuse was turned off, one `max` run showed 0 of 119 out of order (one sample, still no guarantee).
  Decide whether `max` is allowed for scored runs, or whether architectures must reorder by `seq`.
- D3 limitations: health checks keep running during a run, including of the architecture under test; one that
  cannot answer `/health` within 3 s while busy shows as down (the run goes on). `config.yaml` is read only at
  start-up. A refused-start message stays on screen until the next control. A mock is recognised only by the name
  `mock` on `/health`. D9 should record the run's `mock` flag and never mark such a run `scored`.
- Building an `httpx.AsyncClient` takes about 260 to 300 ms on this machine and blocks the event loop; the
  dispatcher builds one per run, before the clock starts.
- Judge model `qwen2.5:7b-instruct` is now listed by `ollama list` (seen while building D5; not run yet).
- D5 limitations: Whitespace runs of hundreds of thousands of characters cannot be counted.
  Code points newer than Unicode 15.0 may count differently from Ollama. The tokenizer follows whatever the local
  `llama3.2:3b` tag points to; re-run `tests/test_tokens.py` after an Ollama or model update.
- Android app tokens not yet shared; the D8 shell uses the unslop defaults until they are.
- Answer key needs `superseded_values` and at least two `escalate` questions, each with `conflict_values` (an ID,
  a dock among them, as the data writes it: "D2").
- Windows Application Control blocks `.venv\Scripts\pytest.exe`, so plain `pytest` does not run; use
  `python -m pytest`.
- Architecture ports in `config.yaml` are placeholders.
- No event shares a timestamp with a question or another event; the D2 tie-break is tested with synthetic
  items.
- `data/answer_key.ndjson` is not tracked by git and needs a separate backup (or separate sharing); a clone does
  not contain it.

## Deferred UI bugs (D8 shell, Opus review passed checkpoint 2; user chose to fix these later)
1. Play and Reset sit 2px off from the selects (`TopBar.tsx:42`).
2. Selected results row has square corners: radius on `<td>` is ignored with `border-collapse` (`Results.tsx:85,91`).
3. Top bar is 65px, rule is 56-64 (`TopBar.tsx:21-22`).
4. Main chart is 65.7% of Results width, just under two thirds (`Results.tsx:112`).
5. Stage counts drop a question at exactly 21:00 or after 09:00 (`shift.ts:76`); take buckets from D7 later.
6. Screen readers: escalation count not announced, feed icons mislabelled, `<time>` lacks `dateTime`.
7. Punctuation in multi-sentence labels; Geist Mono used on "Demo data".
8. The clock shows no seconds and looks frozen at 1x (`shift.ts:15`).
10. Play loses keyboard focus when it becomes disabled at 09:00.
(Review bug 9, no shift-ended message at 09:00, was approved for fixing now.)

The panel is now pinned (D6). Undecided: remove amber from the open-count label.

## D1 (bug fixes passed Opus re-review); remaining low findings, not fixed
1. `wait_until` reads the reset counter when first run, not when called (`clock.py:213-224`); reviewer advises
   fixing before D2. Awaiting user approval.
2. At max speed, a release loop body awaiting a later target through another task hangs: D2 must not do this.
3. At max speed, D2 must iterate a release in one task inside `contextlib.aclosing`.
4. The last release item does not hold the end of shift: D2 waits for `end` after its loop and logs the item's
   own timestamp as `sim_time`.
5. `wake()` raises if an old event loop was closed without cancelling its tasks.
6. Shutdown signal wrapper could call uvicorn's handler first (`api.py:39-41`).

## D4 re-review (passed, final: 202 tests, `npm run build` passes)
Not fixed, user's choice:
- A failed run does not show the count of unwritten answer lines on the page (`live.py:93`).
- An abandoned run drops waiting answer lines without a log message.
- D3: an unexpected `prepare` error reaches the page as "The backend did not respond" (`live.py:175`).
- D3: comparison table body is empty if `config.yaml` holds only mock entries.

## D5 review (passed, checkpoint 4 passes; 234 tests, `npm run build` passes)
Findings, fixed in the D6 step (user approved), fixes passed Opus re-review:
1. A text that cannot be counted gets a null figure and escapes its budget flag (`recorder.py:224-253`).
2. `test_counts_match_ollama_on_varied_texts` errors instead of skipping without the model (`test_tokens.py:347`).
3. A reply of several MB blocks the event loop while counted (`recorder.py:225-227`).
4. Build time shows two precisions in the live feed; stale comment (`LiveFeed.tsx:32-33,71`).

Next: D7 evaluator. The user approved it; it starts after the user compacts the session. The user also asked to
auto-fix D7 bugs and then test the whole system. The D7 review also re-checks the three small fixes above.
The D8 results view, D9 and the baselines are not approved.

## Handover before D7 (written before the user compacts)
- User instruction: build D7, have Opus review it, fix all its bugs without asking, re-review, then test whether
  the whole system works (full shift to scored report, against the mock). Also re-check the last three D6 fixes in
  the D7 review. Report time per module, bugs fixed and status. Time log is in the session scratchpad
  (`timing.txt`): D6 with D5 fixes started 18:08 on 2026-12-05.
- Judge model `qwen2.5:7b-instruct` is installed in Ollama.
- Do not build the D8 results view, D9 or the baselines without approval.

## State after D7 (2026-12-05)
- Last completed full suite: 498 passed. After the final comma fix in `values.py` only `tests/test_evaluator.py` was run (231 passed); that fix is not reviewed. A final full-suite run was cancelled by the user.
- Whole-system test (D1-D7, headless browser, mock, real judge) passed before the last two small fix rounds.
- Next: user tests manually. D8 results view, D9 and baselines are not approved.
