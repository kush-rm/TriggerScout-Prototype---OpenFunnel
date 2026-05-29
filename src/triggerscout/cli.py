"""TriggerScout CLI — entry point for `triggerscout run` and `triggerscout eval`.

Usage:
    triggerscout run  --source sample --limit 10
    triggerscout run  --source hn --limit 20
    triggerscout eval

The CLI loads .env automatically so secrets never need to be passed on the
command line.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler

console = Console()

# Load .env before any imports that read env vars
load_dotenv()

# ── Logging setup (rich) ──────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
)
logger = logging.getLogger(__name__)


def _check_api_key() -> None:
    """Abort if ANTHROPIC_API_KEY is not set."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print(
            "[bold red]ERROR:[/bold red] ANTHROPIC_API_KEY not set. "
            "Copy .env.example → .env and add your key."
        )
        sys.exit(1)


# ── run command ───────────────────────────────────────────────────────────────

async def _run_async(
    source: str,
    limit: int | None,
    config_dir: str,
    results_dir: str,
    verbose: bool,
) -> None:
    """Async implementation of `triggerscout run`."""
    if verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    from triggerscout.agent.pipeline import Pipeline
    from triggerscout.observability import build_run_summary, print_run_summary
    from triggerscout.store import SignalStore

    results_path = Path(results_dir)
    store = SignalStore(
        db_path=results_path / "triggerscout.db",
        results_jsonl=results_path / "scored_signals.jsonl",
    )

    started_at = datetime.now(timezone.utc)
    pipeline = Pipeline(config_dir=config_dir, store=store)

    # Build the signal source
    if source == "sample":
        from triggerscout.sources.sample import SampleSource
        src = SampleSource()
        signal_stream = src.fetch(limit=limit)
    elif source == "hn":
        from triggerscout.sources.hackernews import HackerNewsSource
        src = HackerNewsSource()
        signal_stream = src.fetch(limit=limit)
    else:
        console.print(f"[red]Unknown source '{source}'. Choose: sample, hn[/red]")
        sys.exit(1)

    console.print(f"\n[bold cyan]TriggerScout[/bold cyan] — source=[bold]{source}[/bold]  limit={limit or 'all'}\n")

    try:
        results = await pipeline.run(signal_stream, limit=limit)
    except Exception as exc:
        console.print(f"[bold red]Pipeline error:[/bold red] {exc}")
        logger.exception("Pipeline failed")
        sys.exit(1)
    finally:
        store.close()

    summary = build_run_summary(
        results=results,
        session_stats=pipeline.session_stats,
        started_at=started_at,
    )
    print_run_summary(summary, results)

    # Write CRM JSONL path
    console.print(f"[dim]CRM-ready JSONL → {results_path / 'scored_signals.jsonl'}[/dim]\n")


def _cmd_run(
    source: str = "sample",
    limit: int | None = None,
    config_dir: str = "config",
    results_dir: str = "results",
    verbose: bool = False,
) -> None:
    """Run the TriggerScout pipeline."""
    _check_api_key()
    asyncio.run(_run_async(source, limit, config_dir, results_dir, verbose))


# ── eval command ──────────────────────────────────────────────────────────────

def _cmd_eval(
    config_dir: str = "config",
    results_dir: str = "results",
    verbose: bool = False,
) -> None:
    """Run the eval harness against labeled_signals.jsonl."""
    _check_api_key()
    # Delegate to the eval script
    import importlib.util
    eval_path = Path(__file__).parent.parent.parent / "eval" / "run_eval.py"
    spec = importlib.util.spec_from_file_location("run_eval", eval_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    asyncio.run(module.main(config_dir=config_dir, results_dir=results_dir, verbose=verbose))


# ── CLI entrypoint ────────────────────────────────────────────────────────────

def app() -> None:
    """Main CLI entry point — simple argv dispatch."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="triggerscout",
        description="Real-time GTM intelligence engine",
    )
    sub = parser.add_subparsers(dest="command")

    # run
    run_p = sub.add_parser("run", help="Process signals and score them.")
    run_p.add_argument("--source", default="sample", choices=["sample", "hn"], help="Signal source (default: sample)")
    run_p.add_argument("--limit", type=int, default=None, help="Max signals to process")
    run_p.add_argument("--config-dir", default="config", help="Config directory (default: config)")
    run_p.add_argument("--results-dir", default="results", help="Results directory (default: results)")
    run_p.add_argument("--verbose", action="store_true", help="Enable DEBUG logging")

    # eval
    eval_p = sub.add_parser("eval", help="Run eval harness on labeled signals.")
    eval_p.add_argument("--config-dir", default="config")
    eval_p.add_argument("--results-dir", default="results")
    eval_p.add_argument("--verbose", action="store_true")

    args = parser.parse_args()

    if args.command == "run":
        _cmd_run(
            source=args.source,
            limit=args.limit,
            config_dir=args.config_dir,
            results_dir=args.results_dir,
            verbose=args.verbose,
        )
    elif args.command == "eval":
        _cmd_eval(
            config_dir=args.config_dir,
            results_dir=args.results_dir,
            verbose=args.verbose,
        )
    else:
        parser.print_help()


if __name__ == "__main__":
    app()
