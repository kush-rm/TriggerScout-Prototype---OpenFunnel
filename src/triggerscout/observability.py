"""Observability — rich run summary, cost estimate, latency stats.

Prints a human-readable table to the terminal using ``rich``.
Also builds a ``RunSummary`` model that callers can persist or log.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box

from triggerscout.agent.client import SessionStats
from triggerscout.models import RunSummary, ScoredSignal, ScoreBucket

console = Console()


def build_run_summary(
    *,
    results: list[ScoredSignal],
    session_stats: SessionStats,
    started_at: datetime,
) -> RunSummary:
    """Assemble a RunSummary from pipeline results and session stats.

    Parameters
    ----------
    results:
        All ScoredSignals returned by the pipeline (cache hits included).
    session_stats:
        Token/latency stats accumulated by the AnthropicClient.
    started_at:
        When the pipeline run started.

    Returns
    -------
    A fully populated RunSummary.
    """
    latencies = [
        r.processing_latency_ms
        for r in results
        if r.processing_latency_ms is not None and not r.was_cache_hit
    ]
    cache_hits = sum(1 for r in results if r.was_cache_hit)
    errors = sum(1 for r in results if r.error is not None)

    return RunSummary(
        run_id=str(uuid.uuid4())[:8],
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
        signals_total=len(results),
        signals_processed=len(results) - cache_hits,
        cache_hits=cache_hits,
        errors=errors,
        total_tokens=session_stats.total_tokens,
        estimated_cost_usd=session_stats.total_cost_usd,
        latencies_ms=latencies,
    )


def print_run_summary(summary: RunSummary, results: list[ScoredSignal]) -> None:
    """Print a rich-formatted run summary table to the terminal."""
    duration = summary.duration_seconds or 0.0

    # ── Header panel ─────────────────────────────────────────────────────────
    console.print()
    console.print(
        Panel.fit(
            f"[bold cyan]TriggerScout[/bold cyan]  [dim]run {summary.run_id}[/dim]",
            border_style="cyan",
        )
    )

    # ── Stats table ───────────────────────────────────────────────────────────
    stats_table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
    stats_table.add_column("Metric", style="dim")
    stats_table.add_column("Value", style="bold")

    stats_table.add_row("Signals ingested", str(summary.signals_total))
    stats_table.add_row("Processed (live)", str(summary.signals_processed))
    stats_table.add_row("Cache hits", str(summary.cache_hits))
    stats_table.add_row("Errors / quarantined", str(summary.errors))
    stats_table.add_row("Total tokens", f"{summary.total_tokens:,}")
    stats_table.add_row("Est. cost", f"${summary.estimated_cost_usd:.4f}")
    stats_table.add_row("Wall time", f"{duration:.1f}s")
    stats_table.add_row(
        "p50 latency",
        f"{summary.p50_latency_ms:.0f}ms" if summary.p50_latency_ms else "—",
    )
    stats_table.add_row(
        "p95 latency",
        f"{summary.p95_latency_ms:.0f}ms" if summary.p95_latency_ms else "—",
    )

    console.print(stats_table)

    # ── Ranked results table ─────────────────────────────────────────────────
    if not results:
        console.print("[dim]No results to display.[/dim]")
        return

    res_table = Table(
        title="Ranked Signals",
        box=box.ROUNDED,
        show_lines=True,
        header_style="bold white on dark_blue",
    )
    res_table.add_column("#", style="dim", width=3)
    res_table.add_column("Company", min_width=18)
    res_table.add_column("Event", min_width=16)
    res_table.add_column("Score", justify="right", width=7)
    res_table.add_column("Bucket", width=6)
    res_table.add_column("Matched Triggers", min_width=20)
    res_table.add_column("Action", min_width=28)

    bucket_colors = {
        ScoreBucket.HOT: "bold red",
        ScoreBucket.WARM: "yellow",
        ScoreBucket.COLD: "dim",
    }

    for i, ss in enumerate(results, 1):
        bucket = ss.bucket
        color = bucket_colors.get(bucket, "white") if bucket else "white"
        bucket_label = f"[{color}]{bucket.value.upper()}[/{color}]" if bucket else "—"
        score_label = f"[{color}]{ss.score}[/{color}]" if ss.score is not None else "—"

        company = (ss.facts.company_name or "Unknown") if ss.facts else "?"
        event = (ss.facts.event_type or "?") if ss.facts else "?"
        matched = ", ".join(
            m.trigger_id for m in ss.trigger_matches if m.matched
        ) or "[dim]none[/dim]"
        action = (
            ss.action_result.recommended_action if ss.action_result else "—"
        )

        res_table.add_row(
            str(i),
            company,
            event,
            score_label,
            bucket_label,
            matched,
            action,
        )

    console.print(res_table)
    console.print()


def print_scored_signal_detail(ss: ScoredSignal) -> None:
    """Print full detail for a single ScoredSignal."""
    score = ss.score or 0
    bucket = ss.bucket.value.upper() if ss.bucket else "?"
    company = ss.facts.company_name if ss.facts else "Unknown"

    console.print(
        Panel(
            f"[bold]{company}[/bold]  score=[bold cyan]{score}[/bold cyan]  [{bucket}]\n\n"
            f"[dim]Signal ID:[/dim] {ss.signal.id}\n"
            f"[dim]Source:[/dim] {ss.signal.source}  |  "
            f"[dim]URL:[/dim] {ss.signal.url or 'N/A'}\n\n"
            f"[bold]Rationale:[/bold]\n{ss.score_result.rationale if ss.score_result else '—'}\n\n"
            f"[bold]Outreach Angle:[/bold]\n"
            f"[italic]{ss.action_result.outreach_angle if ss.action_result else '—'}[/italic]",
            title=f"Signal Detail — {company}",
            border_style="cyan",
        )
    )
