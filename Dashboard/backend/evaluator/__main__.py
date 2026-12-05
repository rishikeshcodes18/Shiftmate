"""``python -m backend.evaluator <run_id> [more run_ids]``

Evaluates each run and writes its report; with several, also a comparison that
joins them. Safe to repeat: verdicts already given come from the cache, and marks
in judge_audit.csv are kept. Do not run it while a scored run is being replayed:
the judge shares the GPU.

Exit status, over all the runs named; where several apply, the first of 1, 2, 3:

1  a run could not be evaluated, or the configuration is unusable
2  all evaluated, but some answers could not be judged (evaluate again); also
   what argparse exits with on a bad command line
3  all evaluated and judged, but a run is incomplete (abandoned, for example)
0  all evaluated, judged and complete
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from backend.evaluator import report
from backend.evaluator.judge import JudgeConfigError, OllamaJudge
from backend.evaluator.loader import EvaluationError
from backend.evaluator.runner import ConfiguredEvaluator, evaluate_run
from backend.registry import ConfigError

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.evaluator", description="Evaluate ShiftMate runs (D7)"
    )
    parser.add_argument("run_ids", nargs="+", metavar="run_id")
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--config", type=Path, default=None, help="default: config.yaml")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        config = args.config or Path(os.environ.get("SHIFTMATE_CONFIG") or ROOT / "config.yaml")
        configured = ConfiguredEvaluator(config)
    except (JudgeConfigError, ConfigError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    reports, failed = [], {}
    run_ids = list(dict.fromkeys(args.run_ids))  # the same run named twice is one run
    for run_id in run_ids:
        if run_id != Path(run_id).name or run_id in (".", ".."):
            failed[run_id] = "a run id is the name of a folder in the runs folder"
        else:
            try:
                found = asyncio.run(
                    evaluate_run(
                        args.runs_dir / run_id,
                        args.data_dir,
                        OllamaJudge(configured.settings),
                        configured.architectures,
                    )
                )
            except EvaluationError as error:
                failed[run_id] = str(error)
            except OSError as error:
                failed[run_id] = f"{type(error).__name__}: {error}"
            else:
                reports.append(found)
                _summarise(found, args.runs_dir / run_id)
                continue
        print(f"error: {run_id}: {failed[run_id]}", file=sys.stderr)
    if len(run_ids) > 1 and reports:
        path, _ = report.compare(reports, args.runs_dir, failed)
        print(f"comparison: {path}")
    if failed:
        return 1
    if not all(found["all_judged"] for found in reports):
        return 2
    return 0 if all(found["complete"] for found in reports) else 3


def _summarise(found: dict, run_dir: Path) -> None:
    judge = found["judge"]
    print(
        f"{found['run_id']}: {judge['judged']} of {judge['answers_to_judge']} answers judged "
        f"({judge['from_cache']} from the cache), {len(judge['too_long_to_judge'])} too long "
        f"to judge; report: {run_dir / report.REPORT_MD}"
    )
    for warning in found["warnings"]:
        print(f"  - {warning}")


if __name__ == "__main__":
    sys.exit(main())
