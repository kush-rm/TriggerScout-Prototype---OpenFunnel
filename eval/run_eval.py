"""Eval harness — runs the scorer over labeled_signals.jsonl and reports metrics.

Metrics reported:
- Bucket accuracy: % of signals where predicted bucket == expected bucket
- Mean Absolute Error (MAE): average |predicted_score - midpoint(expected_range)|
- Per-bucket precision/recall
- Confusion matrix (hot/warm/cold)

Usage:
    python eval/run_eval.py
    triggerscout eval
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table
from rich import box

load_dotenv()

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

console = Console()
logger = logging.getLogger(__name__)

LABELED_PATH = Path(__file__).parent / "labeled_signals.jsonl"
CONFIG_DIR = Path(__file__).parent.parent / "config"


def _load_labeled() -> list[dict]:
    records = []
    with LABELED_PATH.open() as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


async def _score_one(record: dict, config_dir: str) -> dict:
    """Run the full pipeline on a single labeled record and return result dict."""
    from triggerscout.agent.client import AnthropicClient, SessionStats
    from triggerscout.agent.extract import extract_facts
    from triggerscout.agent.score import score_signal
    from triggerscout.agent.triggers import TriggerCompiler, load_triggers
    from triggerscout.models import Signal, SignalType
    import yaml

    signal = Signal(
        id=record["id"],
        source="eval",
        signal_type=SignalType(record.get("signal_type", "other")),
        raw_text=record["raw_text"],
        url=record.get("url"),
    )

    with open(Path(config_dir) / "product.yaml") as f:
        product_config = yaml.safe_load(f)

    triggers = load_triggers(str(Path(config_dir) / "triggers.yaml"))

    session = SessionStats()
    client = AnthropicClient(session_stats=session)

    # Extract
    facts, _ = await extract_facts(signal, client)

    # Match triggers
    compiler = TriggerCompiler(client)
    matches = await asyncio.gather(
        *[compiler.match(t, facts, signal.raw_text) for t in triggers]
    )

    # Score
    score_result, _ = await score_signal(
        signal.id, facts, list(matches), client, product_config
    )

    return {
        "id": record["id"],
        "predicted_score": score_result.score,
        "predicted_bucket": score_result.bucket.value,
        "expected_bucket": record["expected_bucket"],
        "expected_score_min": record["expected_score_min"],
        "expected_score_max": record["expected_score_max"],
        "label_rationale": record.get("label_rationale", ""),
        "predicted_rationale": score_result.rationale,
    }


def _compute_metrics(results: list[dict]) -> dict:
    """Compute bucket accuracy, MAE, and per-bucket counts."""
    correct = 0
    abs_errors = []
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for r in results:
        pred_bucket = r["predicted_bucket"]
        exp_bucket = r["expected_bucket"]
        confusion[exp_bucket][pred_bucket] += 1
        if pred_bucket == exp_bucket:
            correct += 1
        # MAE uses midpoint of expected range
        midpoint = (r["expected_score_min"] + r["expected_score_max"]) / 2
        abs_errors.append(abs(r["predicted_score"] - midpoint))

    return {
        "bucket_accuracy": correct / len(results),
        "mae": sum(abs_errors) / len(abs_errors),
        "correct": correct,
        "total": len(results),
        "confusion": dict(confusion),
    }


def _print_results(results: list[dict], metrics: dict) -> None:
    """Print a rich-formatted eval report."""
    console.print("\n[bold cyan]TriggerScout Eval Harness[/bold cyan]\n")

    # Per-signal table
    tbl = Table(box=box.ROUNDED, show_lines=True, header_style="bold white on dark_blue")
    tbl.add_column("ID", width=10)
    tbl.add_column("Expected", width=6)
    tbl.add_column("Predicted", width=9)
    tbl.add_column("Score", width=6, justify="right")
    tbl.add_column("Exp Range", width=10)
    tbl.add_column("Pass?", width=6)

    for r in results:
        ok = r["predicted_bucket"] == r["expected_bucket"]
        pass_icon = "[green]PASS[/green]" if ok else "[red]FAIL[/red]"
        tbl.add_row(
            r["id"],
            r["expected_bucket"].upper(),
            r["predicted_bucket"].upper(),
            str(r["predicted_score"]),
            f"{r['expected_score_min']}-{r['expected_score_max']}",
            pass_icon,
        )
    console.print(tbl)

    # Summary
    acc = metrics["bucket_accuracy"] * 100
    mae = metrics["mae"]
    acc_color = "green" if acc >= 75 else "yellow" if acc >= 60 else "red"
    mae_color = "green" if mae <= 15 else "yellow" if mae <= 25 else "red"

    console.print(f"\n[bold]Bucket Accuracy:[/bold]  [{acc_color}]{acc:.1f}%[/{acc_color}]  ({metrics['correct']}/{metrics['total']})")
    console.print(f"[bold]Mean Abs Error:[/bold]   [{mae_color}]{mae:.1f} points[/{mae_color}]")

    # Confusion matrix
    console.print("\n[bold]Confusion Matrix[/bold] (rows=expected, cols=predicted):")
    cm_tbl = Table(box=box.SIMPLE)
    cm_tbl.add_column("↓exp \\ pred→", style="bold")
    for b in ["hot", "warm", "cold"]:
        cm_tbl.add_column(b.upper(), justify="right")
    for exp_b in ["hot", "warm", "cold"]:
        row = [exp_b.upper()]
        for pred_b in ["hot", "warm", "cold"]:
            count = metrics["confusion"].get(exp_b, {}).get(pred_b, 0)
            row.append(str(count))
        cm_tbl.add_row(*row)
    console.print(cm_tbl)
    console.print()


async def main(
    config_dir: str = str(CONFIG_DIR),
    results_dir: str = "results",
    verbose: bool = False,
) -> None:
    """Run the full eval harness."""
    if verbose:
        logging.basicConfig(level=logging.DEBUG)

    records = _load_labeled()
    console.print(f"[dim]Loaded {len(records)} labeled signals from {LABELED_PATH}[/dim]")

    sem = asyncio.Semaphore(3)

    async def _run_one(rec):
        async with sem:
            try:
                return await _score_one(rec, config_dir)
            except Exception as exc:
                console.print(f"[red]ERROR scoring {rec['id']}: {exc}[/red]")
                return None

    tasks = [_run_one(r) for r in records]
    raw_results = await asyncio.gather(*tasks)
    results = [r for r in raw_results if r is not None]

    if not results:
        console.print("[red]No results — check your API key and config.[/red]")
        return

    metrics = _compute_metrics(results)
    _print_results(results, metrics)

    # Write eval results to JSONL
    out_path = Path(results_dir) / "eval_results.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w") as f:
        for r in results:
            f.write(json.dumps(r) + "\n")
    console.print(f"[dim]Eval results written to {out_path}[/dim]")


if __name__ == "__main__":
    asyncio.run(main())
