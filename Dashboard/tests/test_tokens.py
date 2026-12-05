"""Tests for D5, the token and budget meter.

Most use a tiny made-up model folder and need no Ollama. Those marked
``needs_model`` read the local ``llama3.2:3b`` model file, and those marked
``needs_ollama`` also ask the running Ollama server to count the same texts (it
loads the model, on the GPU if there is one). Both skip, saying why, without them.
"""

import asyncio
import json
import random
import struct
import time

import httpx
import pytest

from backend.api import create_app
from backend.clock import SHIFT_START, SimClock
from backend.dispatcher import Dispatcher, load_timeline
from backend.recorder import ANSWER_FIELDS, Recorder
from backend.tokens import (
    OllamaTokenizer,
    TokenizerError,
    budget_violations,
    find_model_file,
    tokenizer_from_config,
)
from tests.test_dispatcher import DATA, LIMIT, ROOT, Recorder as Observed, log_lines, mock_process, serve, until
from tests.test_recorder import answer, lines, outcome, record
from tests.test_run_api import MockRegistry, following, post

OLLAMA = "http://127.0.0.1:11434"


def configured() -> OllamaTokenizer:
    return tokenizer_from_config(ROOT / "config.yaml")


def no_model() -> str | None:
    tokenizer = configured()
    try:
        find_model_file(tokenizer.model, tokenizer.models_dir)
    except TokenizerError as error:
        return str(error)
    return None


NO_MODEL = no_model()
needs_model = pytest.mark.skipif(NO_MODEL is not None, reason=f"no local model file: {NO_MODEL}")


@pytest.fixture(scope="module")
def llama() -> OllamaTokenizer:
    # Skipped here too: a test without ``needs_model`` would otherwise error.
    if NO_MODEL is not None:
        pytest.skip(f"no local model file: {NO_MODEL}")
    tokenizer = configured()
    tokenizer.load()
    return tokenizer


# -- a made-up model folder --------------------------------------------------


def _string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _strings(key: str, values: list[str]) -> bytes:
    body = b"".join(map(_string, values))
    return _string(key) + struct.pack("<IIQ", 9, 8, len(values)) + body


def _text(key: str, value: str) -> bytes:
    return _string(key) + struct.pack("<I", 8) + _string(value)


def _numbers(key: str, values: list[int]) -> bytes:
    return _string(key) + struct.pack(f"<IIQ{len(values)}i", 9, 5, len(values), *values)


def gguf(pre: str = "llama-bpe") -> bytes:
    """Every byte, the pair "ab", and one special token."""
    printable = [*range(33, 127), *range(161, 173), *range(174, 256)]
    written = {byte: chr(byte) for byte in printable}
    others = [byte for byte in range(256) if byte not in written]
    written.update({byte: chr(256 + number) for number, byte in enumerate(others)})
    tokens = [written[byte] for byte in range(256)] + ["ab", "<|eot_id|>"]
    entries = [
        _text("general.architecture", "llama"),
        _strings("tokenizer.ggml.merges", ["a b", "c d"]),  # stepped over
        _numbers("some.numbers", [1, 2, 3]),  # stepped over
        _string("some.flag") + struct.pack("<I?", 7, True),
        _text("tokenizer.ggml.model", "gpt2"),
        _text("tokenizer.ggml.pre", pre),
        _strings("tokenizer.ggml.tokens", tokens),
        _numbers("tokenizer.ggml.token_type", [1] * 257 + [3]),
    ]
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(entries)) + b"".join(entries)


def model_folder(root, content: bytes | None, name: str = "llama3.2", tag: str = "3b"):
    """An Ollama model folder; with no ``content`` the manifest points at nothing."""
    manifest = root / "manifests" / "registry.ollama.ai" / "library" / name / tag
    manifest.parent.mkdir(parents=True)
    layers = [
        {"mediaType": "application/vnd.ollama.image.license", "digest": "sha256:bb"},
        {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:aa"},
    ]
    manifest.write_text(json.dumps({"layers": layers}), encoding="utf-8")
    if content is not None:
        (root / "blobs").mkdir()
        (root / "blobs" / "sha256-aa").write_bytes(content)
    return root


def small(tmp_path) -> OllamaTokenizer:
    tokenizer = OllamaTokenizer(models_dir=model_folder(tmp_path / "models", gguf()))
    tokenizer.load()
    return tokenizer


@pytest.mark.parametrize(
    "text, count",
    [("", 0), ("a", 1), ("ab", 1), ("abab", 2), ("abc", 2), ("த", 3), ("<|eot_id|>ab", 2)],
)
def test_known_strings_with_a_made_up_vocabulary(tmp_path, text, count):
    assert small(tmp_path)(text) == count


@pytest.mark.parametrize(
    "content, said",
    [
        (None, "ollama pull llama3.2:3b"),
        (b"not a model", "not a GGUF file"),
        (gguf()[:300], "cannot be read as a tokenizer"),
        (gguf(pre="qwen2"), "not gpt2/llama-bpe"),
    ],
)
def test_a_model_that_cannot_be_used_says_why(tmp_path, content, said):
    tokenizer = OllamaTokenizer(models_dir=model_folder(tmp_path / "models", content))
    with pytest.raises(TokenizerError, match=said):
        tokenizer.load()
    assert not tokenizer.loaded
    with pytest.raises(TokenizerError, match="not loaded"):
        tokenizer("a")


def test_a_model_pulled_later_is_found(tmp_path):
    tokenizer = OllamaTokenizer(models_dir=tmp_path / "models")
    with pytest.raises(TokenizerError, match="is not in .*ollama pull llama3.2:3b"):
        tokenizer.load()
    model_folder(tmp_path / "models", gguf())
    tokenizer.load()
    assert tokenizer("ab") == 1


def test_a_text_the_tokenizer_cannot_take_is_an_error_and_not_a_crash(tmp_path):
    with pytest.raises(TokenizerError):
        small(tmp_path)(" " * 2_000_000)  # overflows the regular expression engine


def test_the_tokenizer_follows_the_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "answering_model: {model: 'some:1b'}\ntokenizer: {models_dir: 'x/y'}\n", encoding="utf-8"
    )
    tokenizer = tokenizer_from_config(path)
    assert tokenizer.model == "some:1b" and tokenizer.models_dir.parts == ("x", "y")
    path.write_text("tokenizer: some/model\n", encoding="utf-8")
    with pytest.raises(TokenizerError, match="models_dir"):
        tokenizer_from_config(path)


# -- budgets -----------------------------------------------------------------


def test_a_figure_at_its_limit_breaks_no_budget():
    assert budget_violations(6000, 2, 1500, 2000) == []
    assert budget_violations(None, None, None, None) == []


def test_each_budget_is_flagged_just_over_its_limit():
    assert budget_violations(6001, 3, 1501, 2000.001) == [
        {"budget": "context_tokens", "value": 6001, "limit": 6000},
        {"budget": "recall_calls", "value": 3, "limit": 2},
        {"budget": "recall_tokens", "value": 1501, "limit": 1500},
        {"budget": "build_ms", "value": 2000.001, "limit": 2000},
    ]


def test_violations_go_to_a_side_file_and_the_answers_line_keeps_its_fields(tmp_path):
    over = answer(context_text="x" * 6001, recall_texts=["y" * 1000, "z" * 501, ""], build_ms=2500)
    within = answer(question_no=8, context_text="x" * 6000, recall_texts=["y" * 1500], build_ms=2000)
    _, [first, second] = record(
        tmp_path, outcome(over), outcome(within, question_no=8), count_tokens=len
    )
    assert [tuple(line) for line in lines(tmp_path)] == [ANSWER_FIELDS] * 2
    assert (lines(tmp_path)[0]["context_tokens"], lines(tmp_path)[0]["recall_tokens"]) == (6001, 1501)
    [flagged] = lines(tmp_path, "budget_violations.ndjson")
    assert (flagged["run_id"], flagged["question_no"]) == ("run-1", 7)
    assert [v["budget"] for v in flagged["violations"]] == [
        "context_tokens", "recall_calls", "recall_tokens", "build_ms"
    ]
    assert list(first.violations) == flagged["violations"] and second.violations == ()


def test_without_counts_the_other_budgets_are_still_flagged(tmp_path):
    def only_short(text):
        if len(text) > 100:
            raise TokenizerError("too much")
        return len(text)

    body = answer(context_text="x" * 101, recall_texts=["a", "b", "c"])
    _, [seen] = record(tmp_path, outcome(body), count_tokens=only_short)
    [line] = lines(tmp_path)
    assert (line["context_tokens"], line["recall_tokens"]) == (None, 3)
    assert [v["budget"] for v in seen.violations] == ["context_tokens", "recall_calls"]
    assert seen.notes == ("context tokens could not be counted: TokenizerError",)


@pytest.mark.parametrize("result", ["timeout", "error"])
def test_a_question_without_an_answer_breaks_no_budget(tmp_path, result):
    _, [seen] = record(tmp_path, outcome(result=result, error="why"), count_tokens=len)
    assert seen.violations == () and not lines(tmp_path, "budget_violations.ndjson")


# -- the API -----------------------------------------------------------------


def test_no_run_starts_without_the_tokenizer(tmp_path):
    tokenizer = OllamaTokenizer(models_dir=tmp_path / "models")
    runs = tmp_path / "runs"

    async def run():
        from backend import mock_arch

        options = {"recall_texts": ["ab", "ab", "ab"]}
        async with serve(mock_arch.create_app(**options)) as mock_url:
            app = create_app(
                data_dir=DATA, runs_dir=runs, registry=MockRegistry(mock_url), tokenizer=tokenizer
            )
            async with serve(app) as url:  # starts although the model is absent
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
                    refused = await post(client, "start", {"architecture": "mock"}, status=503)
                    assert "no run was started" in refused["detail"]
                    assert "ollama pull llama3.2:3b" in refused["detail"]
                    assert (await client.get("/api/run")).json()["run"] is None
                    assert not runs.exists() or not list(runs.iterdir())
                    async with httpx.AsyncClient(trust_env=False) as other:
                        reached = (await other.get(f"{mock_url}/received")).json()
                    assert reached["run_id"] is None  # never reset

                    model_folder(tmp_path / "models", gguf())
                    async with following(client) as stream:
                        await post(client, "speed", {"speed": "max"})
                        run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                        await until(lambda: len(stream.of("answer")) == 20, 30)
                    return run_id, stream

    run_id, stream = asyncio.run(run())
    recorded = log_lines(runs / run_id, "answers.ndjson")
    assert all(line["context_tokens"] > 0 and line["recall_tokens"] == 3 for line in recorded)
    assert all(
        message["violations"] == [{"budget": "recall_calls", "value": 3, "limit": 2}]
        for message in stream.of("answer")
    )
    assert len(log_lines(runs / run_id, "budget_violations.ndjson")) == 20


def test_the_tokenizer_is_loaded_when_the_server_starts(tmp_path):
    tokenizer = OllamaTokenizer(models_dir=model_folder(tmp_path / "models", gguf()))

    async def run():
        app = create_app(
            data_dir=DATA, runs_dir=tmp_path, registry=MockRegistry(), tokenizer=tokenizer
        )
        async with serve(app):
            return tokenizer.loaded

    assert asyncio.run(run())


# -- the real tokenizer ------------------------------------------------------

# Token ids as Ollama 0.40.16's own tokenizer gave them for llama3.2:3b.
KNOWN = {
    "hello world": [15339, 1917],
    "No. ORD404 is cancelled.": [2822, 13, 70369, 7507, 374, 26765, 13],
    "2026-12-04T09:00:00 1234567": [
        2366, 21, 12, 717, 12, 2371, 51, 2545, 25, 410, 25, 410, 220, 4513, 10961, 22
    ],
    "Karthik Raja at Tiruchirappalli": [
        42, 47601, 1609, 432, 19580, 520, 83655, 1412, 404, 680, 96893
    ],
    "கிடங்கு ₹1,23,456": [
        20627, 243, 100112, 253, 20627, 247, 64500, 243, 84298, 90891, 16, 11, 1419, 11, 10961
    ],
    "it's I'M\n\n  ok  ": [275, 596, 358, 28703, 271, 220, 5509, 256],
    "<|start_header_id|>user<|end_header_id|>\n\nhi<|eot_id|>": [
        128006, 882, 128007, 271, 6151, 128009
    ],
    "café \U0001f600": [936, 59958, 91416],
}  # fmt: skip


@needs_model
@pytest.mark.parametrize("text", KNOWN)
def test_known_strings_match_the_tokenizers_own_ids(llama, text):
    assert llama.encode(text) == KNOWN[text]
    assert llama(text) == len(KNOWN[text])


def dataset_lines() -> list[str]:
    found = []
    for name in ("shift_events.ndjson", "employee_questions.ndjson"):
        for line in (DATA / name).read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            found.append(f"{item['timestamp']} {item['author']}: {item['text']}")
    return found


def context_of(tokenizer: OllamaTokenizer, size: int) -> str:
    """Shift lines, repeated, cut to at most ``size`` tokens and close to it."""
    whole = "\n".join(dataset_lines())
    text = whole
    while tokenizer(text) < size:
        text += "\n" + whole
    ids = tokenizer.encode(text)
    cut = len(text) * size // len(ids)
    while tokenizer(text[:cut]) > size:
        cut -= 20
    return text[:cut]


def ollama_unavailable() -> str | None:
    if NO_MODEL is not None:
        return NO_MODEL
    try:
        with httpx.Client(trust_env=False, timeout=3) as client:
            names = {m["name"] for m in client.get(f"{OLLAMA}/api/tags").json()["models"]}
    except Exception as error:
        return f"the Ollama server at {OLLAMA} did not answer ({type(error).__name__})"
    model = configured().model
    return None if model in names else f"the Ollama server does not list {model}"


def test_counts_match_ollama_on_varied_texts(llama):
    if reason := ollama_unavailable():
        pytest.skip(reason)
    shift = dataset_lines()
    rng = random.Random(5)
    texts = [
        *KNOWN,
        *shift[:15],
        *shift[-15:],
        (DATA / "seed.sql").read_text(encoding="utf-8"),
        "\n".join(shift[:60]),
        "\n".join(shift[:60]) + "\nand one more line",  # shares a cached prefix
        context_of(llama, 6000),
        context_of(llama, 7500),
        "Meenakshi Sundaram, Thoothukudi, Coimbatore, Tiruchirappalli, Madurai",
        "கார்த்திக் ராஜா கோயம்புத்தூர் கிடங்கு",
        "1234567890123 3.14159 12.5% WH-CHN-01 ORD404 ₹1,23,456.78",
        "emoji \U0001f600\U0001f468‍\U0001f469 café naïve 中文 한글 İ ſ 'ſ",
        "<|begin_of_text|>twice <|eot_id|> and <|not_special|>",
        "a\x00b\x01  　   \t\r\n\r\n",
        "x" + " " * 500 + "y" + "\n" * 90 + "!" * 300,
        *(" | ".join(rng.sample(shift, rng.randint(2, 12))) for _ in range(30)),
    ]
    options = {"num_predict": 1, "num_ctx": 8192, "temperature": 0}  # 0 would not limit it
    different = []
    with httpx.Client(base_url=OLLAMA, trust_env=False, timeout=240) as client:
        for text in texts:
            request = {"model": llama.model, "prompt": text, "raw": True, "stream": False,
                       "keep_alive": "30s", "options": options}  # fmt: skip
            response = client.post("/api/generate", json=request)
            response.raise_for_status()
            theirs = response.json()["prompt_eval_count"]
            # Ollama puts one begin-of-text token in front of a raw prompt.
            if theirs != llama(text) + 1:
                different.append((text[:60], llama(text) + 1, theirs))
    assert not different


@pytest.mark.slow
@needs_model
def test_counting_a_full_context_keeps_the_600x_shift_on_time(llama, tmp_path, capsys):
    timeline = load_timeline(DATA)
    context, recall = context_of(llama, 6000), context_of(llama, 750)
    (tmp_path / "context.txt").write_text(context, encoding="utf-8", newline="")
    (tmp_path / "recall.txt").write_text(recall, encoding="utf-8", newline="")
    took = []

    def timed(text):
        began = time.perf_counter()
        count = llama(text)
        took.append(time.perf_counter() - began)
        return count

    async def run(url):
        observed = Observed()
        clock = SimClock(speed=600)
        recorder = Recorder("run-1", "mock", tmp_path, timed)
        dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder, observed])
        task = asyncio.create_task(dispatcher.run())
        await asyncio.sleep(0.05)
        began = time.perf_counter()
        clock.play()
        await task
        return observed, began

    options = [
        "--context-file", str(tmp_path / "context.txt"),
        "--recall-file", str(tmp_path / "recall.txt"),
        "--recall-file", str(tmp_path / "recall.txt"),
    ]  # fmt: skip
    with mock_process(*options) as url:
        observed, began = asyncio.run(run(url))

    late = [
        send.sent_perf - began - (item.time - SHIFT_START).total_seconds() / 600
        for send, item in zip(observed.sends, timeline)
    ]
    recorded = log_lines(tmp_path, "answers.ndjson")
    with capsys.disabled():
        print(
            f"\n600x counting {recorded[0]['context_tokens']} context and "
            f"{recorded[0]['recall_tokens']} recall tokens per answer: send lateness max "
            f"{max(late) * 1000:.2f} ms; one count at most {max(took) * 1000:.2f} ms"
        )
    assert len(late) == 140 and len(recorded) == 20
    assert all(5900 <= line["context_tokens"] <= 6000 for line in recorded)
    assert all(line["context_tokens"] == llama(context) for line in recorded)
    assert all(line["recall_tokens"] == 2 * llama(recall) <= 1500 for line in recorded)
    assert max(late) <= LIMIT
    assert not (tmp_path / "budget_violations.ndjson").exists()
