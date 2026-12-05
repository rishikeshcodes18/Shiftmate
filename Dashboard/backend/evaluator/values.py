"""D7: whether a text states a value, decided without a model.

Used for the ``conflict_values`` of the answer key: each must be written out in
one of an escalation's competing values. A model can be talked into taking "the
price-list value" for a value; this cannot.

Both sides are normalised: case, width and dash forms, thousands separators
(41,000 and 1,20,000), trailing zeros of a decimal (41.50 is 41.5), a missing
leading zero (.5 is 0.5, though "no.5" states 5) and "Rs41".
A value is then looked for as its runs of digits and of letters, in order:

- digits and letters may be joined or apart (ORD404, ORD-404, ORD 404), and a
  word may have ":" or "=" before its number (dock 3 in {"dock": 3});
- two runs of digits keep their punctuation (21:30 is not 21 30);
- a number is not found inside a longer one (41 in 410, 4.41, 41:00, 12-41 or,
  with no space after the comma, 12,41 and 41,5) or inside an ID (ORD41,
  ORD-41), but is before a known unit (41kg, 9pm);
- a word is not found inside a longer one.

Each competing value must hold one value, written on its own. Two numbers joined
directly, with no space, by a hyphen or dash, "/", ":", "." or "," ("40-45
cartons", "20/25", "41,50") are not stated, and "x20" does not state 20: they
cannot be told reliably from a decimal, a time, a date or an ID, so they are not
guessed at. Other ways of writing a range or a pair are not detected: "40..45",
"40~45" and "40 - 45" state both numbers, and "1..5" states 5.

Nothing is translated: "forty-one" does not state 41, nor "Rs 41" the value
"41 rupees". So a key should give each value as short as it can be: a quantity or
price as the bare number, and an ID or a name as it is given. The data writes a
dock as an ID ("D2"), so its value is "D2", which "dock 2" does not state.
"""

import re
import unicodedata
from collections.abc import Sequence

_DASHES = str.maketrans(
    {**dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"), "\u2019": "'"}
)
_ESCAPES = re.compile(r"\\[ntr]")  # of a competing value that was given as JSON
_CURRENCY = re.compile(r"(?<![^\W\d_])(rs\.?|inr)(?=\d)")
_GROUPED = re.compile(r"(?<!\d)(?<!\d[.,])\d{1,3}(?:,\d{2,3})*,\d{3}(?!\d|,\d)")
_LEADING_POINT = re.compile(r"(?<![\w.])\.(?=\d)")  # .5, but not no.5
_DECIMAL = re.compile(r"(?<!\d)(?<!\d\.)(\d+)\.(\d+)(?!\d|\.\d)")
_RUN = re.compile(r"\d+(?:\.\d+)*|[^\W\d_]+")
_UNITS = (
    "kg kgs g gm t mt l ltr ml m cm mm km pc pcs nos ea unit units pallet pallets box boxes "
    "bag bags crate crates carton cartons drum drums roll rolls rs inr rupees am pm h hr hrs "
    "min mins s sec st nd rd th x"
).split()


def _decimal(match: re.Match) -> str:
    fraction = match[2].rstrip("0")
    return f"{match[1]}.{fraction}" if fraction else match[1]


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().translate(_DASHES)
    text = _CURRENCY.sub(r"\1 ", _ESCAPES.sub(" ", text))
    text = _GROUPED.sub(lambda match: match[0].replace(",", ""), text)
    text = _LEADING_POINT.sub("0.", text)
    return _DECIMAL.sub(_decimal, text)


def has_content(value: str) -> bool:
    """Whether there is anything to look for."""
    return _RUN.search(normalise(value)) is not None


def _pattern(value: str) -> re.Pattern | None:
    value = normalise(value)
    runs = list(_RUN.finditer(value))
    if not runs:
        return None
    digits = [run[0][0].isdigit() for run in runs]
    body = re.escape(runs[0][0])
    for before, run, was, is_ in zip(runs, runs[1:], digits, digits[1:]):
        gap = value[before.end() : run.start()]
        if is_ and not was:
            joint = r"""[\s\-_#:="']*"""  # also as JSON gives it: "dock": 3
        elif was and not is_:
            joint = r"[\s\-_#]*"
        elif was:
            joint = rf"\s*{re.escape(gap.strip())}\s*" if gap.strip() else r"\s+"
        else:
            joint = r"[\s\-_]+" if any(map(str.isspace, gap)) else r"[\s\-_']*"
        body += joint + re.escape(run[0])
    if not digits[0]:
        start = r"(?<![^\W_])"
    elif value[: runs[0].start()].endswith("-") and not value[: runs[0].start() - 1][-1:].isalnum():
        start = r"(?<![^\W_])-"  # a negative number needs its sign
    else:
        # Not the tail of a number or ID, and not a negative number.
        start = r"(?<!\d)(?<!\d[.,:/\-])(?<![^\W\d_])(?<![^\W\d_][\-_#])(?<!^-)(?<![\s(\[:=]-)"
    if not digits[-1]:
        end = r"(?![^\W_])"
    else:
        end = r"(?!\d)(?![.,:/\-]\d)"
        if digits[0]:
            end += rf"(?:(?![^\W\d_])|(?=(?:{'|'.join(_UNITS)})(?![^\W_])))"
        else:
            end += r"(?![^\W\d_])"
    return re.compile(start + body + end)


def states(text: str, value: str) -> bool:
    pattern = _pattern(value)
    return pattern is not None and pattern.search(normalise(text)) is not None


def missing(values: Sequence[str], competing: Sequence[str]) -> tuple[int, ...]:
    """The positions, from 1, of the values that no competing value states."""
    return tuple(
        position
        for position, value in enumerate(values, start=1)
        if not any(states(text, value) for text in competing)
    )
