"""D5: the token and budget meter.

Tokenizer
---------
Tokens are counted with the tokenizer of the fixed answering model, read from the
model file (GGUF) that the local Ollama install already holds. The file is only
read: nothing is downloaded, copied into the repo or changed, and the model is
never called to count. The Ollama server does not have to be running.

The GGUF holds the vocabulary (``tokenizer.ggml.tokens``) of a byte level BPE of
the ``llama-bpe`` kind. A token's id is its merge rank, so ``tiktoken`` can do
the encoding from the vocabulary alone. ``tests/test_tokens.py`` checks the
counts against Ollama's own.

A count is of the text alone: no begin-of-text token is added and no chat
template. Special tokens written out in the text, such as ``<|eot_id|>``, count as
the one token the model reads them as.

Budgets
-------
``budget_violations`` flags a context over 6,000 tokens, more than 2 recall calls,
recall results over 1,500 tokens and a ``build_ms`` over 2,000. Each limit itself
is allowed. A text that was sent but cannot be counted breaks its budget too, with
the value null and the reason: otherwise it would escape the budget.
``build_ms`` is the architecture's own figure.
"""

import logging
import mmap
import os
import struct
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import tiktoken
import yaml

log = logging.getLogger(__name__)

MAX_CONTEXT_TOKENS = 6000
MAX_RECALL_CALLS = 2
MAX_RECALL_TOKENS = 1500
MAX_BUILD_MS = 2000

DEFAULT_MODEL = "llama3.2:3b"

# The pre-tokenizer of Llama 3, which llama.cpp calls "llama-bpe".
_PATTERN = (
    r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}{1,3}"
    r"| ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+"
)

# token_type values of a GGUF vocabulary
_NORMAL = 1
_CONTROL = 3

# GGUF value types of a fixed size, as struct formats
_SCALARS = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?",
    10: "<Q", 11: "<q", 12: "<d",
}  # fmt: skip
_STRING = 8
_ARRAY = 9


class TokenizerError(Exception):
    """The tokenizer cannot be loaded, or a text cannot be counted."""


def budget_violations(
    context_tokens: int | None,
    recall_calls: int | None,
    recall_tokens: int | None,
    build_ms: float | None,
    uncounted: Mapping[str, str] | None = None,
) -> list[dict]:
    """The budgets that were broken, each as ``budget``, ``value`` and ``limit``.

    ``uncounted`` names the budgets whose text could not be counted, with why:
    each is broken, with ``value`` None and a ``reason``. Any other figure that
    is not known flags nothing.
    """
    uncounted = uncounted or {}
    checks = (
        ("context_tokens", context_tokens, MAX_CONTEXT_TOKENS),
        ("recall_calls", recall_calls, MAX_RECALL_CALLS),
        ("recall_tokens", recall_tokens, MAX_RECALL_TOKENS),
        ("build_ms", build_ms, MAX_BUILD_MS),
    )
    broken = []
    for budget, value, limit in checks:
        if budget in uncounted:
            found = {"budget": budget, "value": None, "limit": limit}
            broken.append({**found, "reason": uncounted[budget]})
        elif value is not None and value > limit:
            broken.append({"budget": budget, "value": value, "limit": limit})
    return broken


# -- finding the model file --------------------------------------------------


def default_models_dir() -> Path:
    return Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")


def find_model_file(model: str, models_dir: Path | None = None) -> Path:
    """The GGUF of an Ollama model such as ``llama3.2:3b``, from its manifest."""
    root = Path(models_dir) if models_dir else default_models_dir()
    name, _, tag = model.partition(":")
    parts = name.split("/")
    if len(parts) == 1:
        parts = ["registry.ollama.ai", "library", *parts]
    elif len(parts) == 2:
        parts = ["registry.ollama.ai", *parts]
    manifest = root.joinpath("manifests", *parts, tag or "latest")
    remedy = (
        f"install Ollama and run `ollama pull {model}`, or set tokenizer.models_dir "
        "in config.yaml (or OLLAMA_MODELS) to Ollama's model folder"
    )
    try:
        # Only this part of the manifest is needed, and JSON is also YAML.
        layers = yaml.safe_load(manifest.read_text(encoding="utf-8"))["layers"]
        [digest] = [
            layer["digest"]
            for layer in layers
            if layer["mediaType"] == "application/vnd.ollama.image.model"
        ]
        blob = root / "blobs" / digest.replace(":", "-")
    except FileNotFoundError:
        raise TokenizerError(f"the model {model} is not in {root}: {remedy}") from None
    except Exception as error:
        raise TokenizerError(
            f"the Ollama manifest {manifest} cannot be read: {type(error).__name__}: {error}"
        ) from error
    if not blob.is_file():
        raise TokenizerError(f"the model file {blob} of {model} is missing: {remedy}")
    return blob


# -- reading the GGUF --------------------------------------------------------


class _Reader:
    def __init__(self, data) -> None:
        self.data = data
        self.at = 0

    def number(self, form: str):
        (value,) = struct.unpack_from(form, self.data, self.at)
        self.at += struct.calcsize(form)
        return value

    def raw(self) -> bytes:
        length = self.number("<Q")
        end = self.at + length
        if end > len(self.data):
            raise ValueError("the file ends inside a string")
        value = self.data[self.at : end]
        self.at = end
        return value

    def value(self, kind: int, keep: bool):
        """Read one value; without ``keep``, step over it and return None."""
        if kind in _SCALARS:
            return self.number(_SCALARS[kind])
        if kind == _STRING:
            if keep:
                return self.raw().decode("utf-8")
            length = self.number("<Q")  # read first: it moves self.at
            self.at += length
            return None
        if kind != _ARRAY:
            raise ValueError(f"unknown value type {kind}")
        item, count = self.number("<I"), self.number("<Q")
        if not keep and item in _SCALARS:
            self.at += count * struct.calcsize(_SCALARS[item])
            return None
        values = [self.value(item, keep) for _ in range(count)]
        return values if keep else None


def read_vocabulary(path: Path) -> tuple[list[str], list[int]]:
    """The tokens and token types of a ``llama-bpe`` GGUF. Opens the file read-only."""
    wanted = {
        "tokenizer.ggml.model",
        "tokenizer.ggml.pre",
        "tokenizer.ggml.tokens",
        "tokenizer.ggml.token_type",
    }
    found = {}
    try:
        with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            reader = _Reader(data)
            if data[:4] != b"GGUF":
                raise ValueError("not a GGUF file")
            reader.at = 4
            version = reader.number("<I")
            if version not in (2, 3):
                raise ValueError(f"GGUF version {version} is not supported")
            reader.number("<Q")  # tensors
            for _ in range(reader.number("<Q")):
                key = reader.raw().decode("utf-8")
                value = reader.value(reader.number("<I"), key in wanted)
                if key in wanted:
                    found[key] = value
                    if len(found) == len(wanted):
                        break
        kind = (found["tokenizer.ggml.model"], found["tokenizer.ggml.pre"])
        if kind != ("gpt2", "llama-bpe"):
            raise ValueError(f"the tokenizer is {kind[0]}/{kind[1]}, not gpt2/llama-bpe")
        return found["tokenizer.ggml.tokens"], found["tokenizer.ggml.token_type"]
    except KeyError as error:
        raise TokenizerError(f"{path} has no {error.args[0]}") from error
    except Exception as error:
        raise TokenizerError(
            f"{path} cannot be read as a tokenizer: {type(error).__name__}: {error}"
        ) from error


def _byte_alphabet() -> dict[str, int]:
    """How a byte level BPE writes each byte as a printable character (GPT-2)."""
    printable = [*range(33, 127), *range(161, 173), *range(174, 256)]
    alphabet = {chr(byte): byte for byte in printable}
    others = (byte for byte in range(256) if byte not in printable)
    alphabet.update({chr(256 + number): byte for number, byte in enumerate(others)})
    return alphabet


def build_encoding(tokens: list[str], types: list[int]) -> tiktoken.Encoding:
    """An encoder for the vocabulary. A token's id is its rank."""
    alphabet = _byte_alphabet()
    ranks: dict[bytes, int] = {}
    special: dict[str, int] = {}
    try:
        for number, (token, kind) in enumerate(zip(tokens, types, strict=True)):
            if kind == _NORMAL:
                ranks[bytes(alphabet[character] for character in token)] = number
            elif kind == _CONTROL:
                special[token] = number
            else:
                raise ValueError(f"token {number} has the type {kind}")
        if any(bytes([byte]) not in ranks for byte in range(256)):
            raise ValueError("the vocabulary does not cover every byte")
        return tiktoken.Encoding(
            "llama-bpe", pat_str=_PATTERN, mergeable_ranks=ranks, special_tokens=special
        )
    except Exception as error:
        raise TokenizerError(f"the vocabulary cannot be used: {error}") from error


# -- the counter -------------------------------------------------------------


class OllamaTokenizer:
    """Counts tokens with the tokenizer of a local Ollama model.

    ``load`` reads the model file (about half a second) and is meant to be done
    before the clock starts. It does nothing once it has succeeded, and a failure
    is not remembered, so a model pulled later is found. Calling the object counts
    one text.
    """

    def __init__(self, model: str = DEFAULT_MODEL, models_dir: Path | None = None) -> None:
        self.model = model
        self.models_dir = models_dir
        self.path: Path | None = None  # the model file, once loaded
        self._encoding: tiktoken.Encoding | None = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._encoding is not None

    def load(self) -> None:
        """Raises ``TokenizerError``."""
        with self._lock:
            if self._encoding is not None:
                return
            began = time.perf_counter()
            path = find_model_file(self.model, self.models_dir)
            encoding = build_encoding(*read_vocabulary(path))
            encoding.encode("Warm up: 21:00, WH-CHN-01 <|eot_id|>", allowed_special="all")
            self.path, self._encoding = path, encoding
            log.info(
                "tokenizer of %s loaded from %s in %.0f ms",
                self.model,
                path,
                (time.perf_counter() - began) * 1000,
            )

    def encode(self, text: str) -> list[int]:
        if self._encoding is None:
            raise TokenizerError("the tokenizer is not loaded")
        try:
            return self._encoding.encode(text, allowed_special="all")
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as error:
            # A panic inside tiktoken is not an Exception, and would end the run.
            raise TokenizerError(f"{type(error).__name__}: {error}") from None

    def __call__(self, text: str) -> int:
        return len(self.encode(text))


def tokenizer_from_config(path: Path) -> OllamaTokenizer:
    """The tokenizer of ``answering_model`` in config.yaml. Loads nothing yet.

    ``tokenizer.models_dir`` says where Ollama keeps its models; without it,
    ``OLLAMA_MODELS`` or ``~/.ollama/models``.
    """
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = config.get("tokenizer") or {}
        if not isinstance(section, dict) or set(section) - {"models_dir"}:
            raise ValueError("'tokenizer' may only hold models_dir")
        model = (config.get("answering_model") or {}).get("model") or DEFAULT_MODEL
        models_dir = section.get("models_dir")
        return OllamaTokenizer(str(model), Path(models_dir).expanduser() if models_dir else None)
    except Exception as error:
        raise TokenizerError(f"{path}: {type(error).__name__}: {error}") from error
