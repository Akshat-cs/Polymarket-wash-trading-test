"""Polymarket wash-trading checker (Bitquery v2 / realtime dataset).

Implements the four wash-trade signals:

  1. trades_per_wallet > 50           (bot churn)
  2. avg_trade_usd     < $5           (synthetic / dust fills)
  3. both_sides_pct    > 70%          (same wallets buy AND sell)
  4. round_trip_ratio  >= 0.9         (per wallet: min(buy,sell)/max(buy,sell))

A market is flagged if 2 or more signals trip.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

# ----------------------------------------------------------------------------
# Bitquery client
# ----------------------------------------------------------------------------

DEFAULT_ENDPOINT = "https://streaming.bitquery.io/eap"


class BitqueryError(RuntimeError):
    pass


class BitqueryClient:
    def __init__(self, token: str, endpoint: str = DEFAULT_ENDPOINT, timeout: int = 60) -> None:
        if not token:
            raise BitqueryError("Missing BITQUERY_TOKEN. Set it in your environment or .env file.")
        self.endpoint = endpoint
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            }
        )

    def query(self, query: str, variables: dict[str, Any] | None = None, retries: int = 3) -> dict[str, Any]:
        payload = {"query": query, "variables": variables or {}}
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                resp = self.session.post(self.endpoint, json=payload, timeout=self.timeout)
                if resp.status_code == 429:
                    wait = 2 ** attempt
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                body = resp.json()
                if "errors" in body and body["errors"]:
                    raise BitqueryError(json.dumps(body["errors"], indent=2))
                return body["data"]
            except (requests.RequestException, BitqueryError) as exc:
                last_err = exc
                if attempt == retries - 1:
                    raise
                time.sleep(2 ** attempt)
        raise BitqueryError(f"Query failed after retries: {last_err}")


# ----------------------------------------------------------------------------
# GraphQL queries
# ----------------------------------------------------------------------------

TOP_MARKETS_QUERY = """
query TopPolymarketMarkets($since: DateTime, $limit: Int!) {
  EVM(dataset: realtime, network: matic) {
    PredictionTrades(
      where: {
        TransactionStatus: { Success: true }
        Block: { Time: { since: $since } }
        Trade: { Prediction: { Marketplace: { ProtocolName: { is: "polymarket" } } } }
      }
      limit: { count: $limit }
      limitBy: { by: Trade_Prediction_Question_Id, count: 1 }
      orderBy: { descendingByField: "volume_usd" }
    ) {
      Trade {
        Prediction {
          Question {
            Id
            MarketId
            Title
            CreatedAt
          }
        }
      }
      volume_usd: sum(of: Trade_OutcomeTrade_CollateralAmountInUSD)
      trades: count
      buyers: count(distinct: Trade_OutcomeTrade_Buyer)
      sellers: count(distinct: Trade_OutcomeTrade_Seller)
    }
  }
}
"""


WALLET_AGG_QUERY = """
query WalletAggregates($questionId: String!, $since: DateTime, $perSide: Int!) {
  EVM(dataset: realtime, network: matic) {
    buyers: PredictionTrades(
      where: {
        TransactionStatus: { Success: true }
        Block: { Time: { since: $since } }
        Trade: { Prediction: { Question: { Id: { is: $questionId } } } }
      }
      limit: { count: $perSide }
      limitBy: { by: Trade_OutcomeTrade_Buyer, count: 1 }
      orderBy: { descendingByField: "usd" }
    ) {
      Trade { OutcomeTrade { Buyer } }
      usd: sum(of: Trade_OutcomeTrade_CollateralAmountInUSD)
      trade_count: count
    }
    sellers: PredictionTrades(
      where: {
        TransactionStatus: { Success: true }
        Block: { Time: { since: $since } }
        Trade: { Prediction: { Question: { Id: { is: $questionId } } } }
      }
      limit: { count: $perSide }
      limitBy: { by: Trade_OutcomeTrade_Seller, count: 1 }
      orderBy: { descendingByField: "usd" }
    ) {
      Trade { OutcomeTrade { Seller } }
      usd: sum(of: Trade_OutcomeTrade_CollateralAmountInUSD)
      trade_count: count
    }
  }
}
"""


# ----------------------------------------------------------------------------
# Wash-trade analyzer
# ----------------------------------------------------------------------------


@dataclass
class WashThresholds:
    trades_per_wallet: float = 50.0
    avg_trade_usd: float = 5.0
    both_sides_pct: float = 70.0   # percentage points
    round_trip_ratio: float = 0.9
    flag_signal_count: int = 2     # market is flagged if >= this many signals trip


@dataclass
class WalletStats:
    address: str
    buy_usd: float
    sell_usd: float
    trade_count: int
    round_trip_ratio: float

    @property
    def total_usd(self) -> float:
        return self.buy_usd + self.sell_usd


@dataclass
class MarketReport:
    question_id: str
    market_id: str
    title: str
    volume_usd: float
    trades: int
    unique_wallets: int
    distinct_buyers: int
    distinct_sellers: int
    trades_per_wallet: float
    avg_trade_usd: float
    both_sides_pct: float
    round_trip_wallets: int
    round_trip_share_pct: float
    avg_round_trip_ratio: float
    median_round_trip_ratio: float
    wash_volume_usd: float          # cumulative min(buy,sell) across round-trip wallets
    wash_volume_share_pct: float    # wash_volume_usd / volume_usd * 100
    sampled: bool                   # True if we hit the per-side wallet cap
    top_suspects: list[WalletStats] = field(default_factory=list)
    signals_tripped: list[str] = field(default_factory=list)
    flagged: bool = False

    @property
    def flag_count(self) -> int:
        return len(self.signals_tripped)


def _to_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def analyze_market(
    meta: dict[str, Any],
    wallet_data: dict[str, Any],
    per_side_cap: int,
    thresholds: WashThresholds,
) -> MarketReport:
    question = meta.get("Trade", {}).get("Prediction", {}).get("Question", {}) or {}
    question_id = question.get("Id") or ""
    market_id = question.get("MarketId") or ""
    title = (question.get("Title") or "").strip()

    volume_usd = _to_float(meta.get("volume_usd"))
    trades = _to_int(meta.get("trades"))
    distinct_buyers = _to_int(meta.get("buyers"))
    distinct_sellers = _to_int(meta.get("sellers"))

    buyers_rows = wallet_data.get("buyers", []) or []
    sellers_rows = wallet_data.get("sellers", []) or []

    buy_map: dict[str, dict[str, float]] = {}
    for row in buyers_rows:
        addr = (((row.get("Trade") or {}).get("OutcomeTrade") or {}).get("Buyer") or "").lower()
        if not addr:
            continue
        buy_map[addr] = {
            "usd": _to_float(row.get("usd")),
            "trades": _to_int(row.get("trade_count")),
        }

    sell_map: dict[str, dict[str, float]] = {}
    for row in sellers_rows:
        addr = (((row.get("Trade") or {}).get("OutcomeTrade") or {}).get("Seller") or "").lower()
        if not addr:
            continue
        sell_map[addr] = {
            "usd": _to_float(row.get("usd")),
            "trades": _to_int(row.get("trade_count")),
        }

    sampled = len(buyers_rows) >= per_side_cap or len(sellers_rows) >= per_side_cap

    all_addrs = set(buy_map) | set(sell_map)
    both_sides = set(buy_map) & set(sell_map)
    unique_wallets = len(all_addrs) if all_addrs else max(distinct_buyers, distinct_sellers, 1)

    trades_per_wallet = trades / unique_wallets if unique_wallets else 0.0
    avg_trade_usd = volume_usd / trades if trades else 0.0
    both_sides_pct = (len(both_sides) / unique_wallets * 100.0) if unique_wallets else 0.0

    ratios: list[float] = []
    wallet_rows: list[WalletStats] = []
    wash_volume_usd = 0.0
    for addr in both_sides:
        b = buy_map[addr]["usd"]
        s = sell_map[addr]["usd"]
        hi = max(b, s)
        if hi <= 0:
            continue
        ratio = min(b, s) / hi
        ratios.append(ratio)
        trade_count_addr = int(buy_map[addr]["trades"]) + int(sell_map[addr]["trades"])
        wallet_rows.append(
            WalletStats(
                address=addr,
                buy_usd=b,
                sell_usd=s,
                trade_count=trade_count_addr,
                round_trip_ratio=ratio,
            )
        )
        if ratio >= thresholds.round_trip_ratio:
            wash_volume_usd += min(b, s)

    high_round_trip = [r for r in ratios if r >= thresholds.round_trip_ratio]
    round_trip_wallets = len(high_round_trip)
    round_trip_share_pct = (round_trip_wallets / unique_wallets * 100.0) if unique_wallets else 0.0
    avg_ratio = sum(ratios) / len(ratios) if ratios else 0.0
    med_ratio = _median(ratios)
    wash_volume_share_pct = (wash_volume_usd * 2 / volume_usd * 100.0) if volume_usd else 0.0

    suspects = [w for w in wallet_rows if w.round_trip_ratio >= thresholds.round_trip_ratio]
    suspects.sort(key=lambda w: min(w.buy_usd, w.sell_usd), reverse=True)
    top_suspects = suspects[:10]

    tripped: list[str] = []
    if trades_per_wallet > thresholds.trades_per_wallet:
        tripped.append(f"trades/wallet>{thresholds.trades_per_wallet:g}")
    if avg_trade_usd < thresholds.avg_trade_usd and trades > 0:
        tripped.append(f"avg_trade_usd<${thresholds.avg_trade_usd:g}")
    if both_sides_pct > thresholds.both_sides_pct:
        tripped.append(f"both_sides>{thresholds.both_sides_pct:g}%")
    if med_ratio >= thresholds.round_trip_ratio and round_trip_wallets >= 3:
        tripped.append(f"median_roundtrip>={thresholds.round_trip_ratio:g}")

    return MarketReport(
        question_id=question_id,
        market_id=market_id,
        title=title,
        volume_usd=volume_usd,
        trades=trades,
        unique_wallets=unique_wallets,
        distinct_buyers=distinct_buyers,
        distinct_sellers=distinct_sellers,
        trades_per_wallet=trades_per_wallet,
        avg_trade_usd=avg_trade_usd,
        both_sides_pct=both_sides_pct,
        round_trip_wallets=round_trip_wallets,
        round_trip_share_pct=round_trip_share_pct,
        avg_round_trip_ratio=avg_ratio,
        median_round_trip_ratio=med_ratio,
        wash_volume_usd=wash_volume_usd,
        wash_volume_share_pct=wash_volume_share_pct,
        sampled=sampled,
        top_suspects=top_suspects,
        signals_tripped=tripped,
        flagged=len(tripped) >= thresholds.flag_signal_count,
    )


# ----------------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------------


def _truncate(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    return text[: max(0, n - 1)].rstrip() + "…"


def _fmt_usd(value: float) -> str:
    if value >= 1_000_000:
        return f"${value/1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value/1_000:.1f}k"
    return f"${value:.2f}"


def render_report(
    reports: Iterable[MarketReport],
    thresholds: WashThresholds,
    console: Console,
    hours: float | None = None,
) -> None:
    reports = list(reports)
    flagged = [r for r in reports if r.flagged]

    header = (
        f"Polymarket wash-trade scan — {len(reports)} markets "
        f"({len(flagged)} flagged ≥{thresholds.flag_signal_count} signals)"
    )
    console.print(f"\n[bold]{header}[/bold]\n")

    cols = (
        ("#",        4,  "right"),
        ("Market",   44, "left"),
        ("Volume",   10, "right"),
        ("Trades",   8,  "right"),
        ("Wallets",  8,  "right"),
        ("T/W",      6,  "right"),
        ("Avg $",    10, "right"),
        ("Both%",    6,  "right"),
        ("RT≥0.9",   12, "right"),
        ("MedRT",    6,  "right"),
        ("Wash$",    7,  "right"),
        ("Signals",  44, "left"),
    )

    def _row(values: list[str], style: str = "") -> None:
        parts = []
        for (label, width, align), val in zip(cols, values):
            v = str(val)
            if len(v) > width:
                v = v[: width - 1] + "…"
            if align == "right":
                parts.append(v.rjust(width))
            else:
                parts.append(v.ljust(width))
        line = "  ".join(parts)
        if style:
            console.print(f"[{style}]{line}[/{style}]")
        else:
            console.print(line)

    _row([c[0] for c in cols], style="bold")
    _row(["-" * c[1] for c in cols])

    for i, r in enumerate(reports, start=1):
        style = "red" if r.flagged else ("yellow" if r.flag_count == 1 else "")
        title = _truncate(r.title or r.question_id, 44)
        if r.sampled:
            title = title[:43] + "*"
        signals = ", ".join(_short_signal(s) for s in r.signals_tripped) or "-"
        _row(
            [
                i,
                title,
                _fmt_usd(r.volume_usd),
                f"{r.trades:,}",
                f"{r.unique_wallets:,}",
                f"{r.trades_per_wallet:.1f}",
                f"${r.avg_trade_usd:,.2f}",
                f"{r.both_sides_pct:.0f}%",
                f"{r.round_trip_wallets} ({r.round_trip_share_pct:.0f}%)",
                f"{r.median_round_trip_ratio:.2f}",
                f"{r.wash_volume_share_pct:.0f}%",
                signals,
            ],
            style=style,
        )

    console.print()
    console.print(
        Panel.fit(
            "Thresholds: "
            f"trades/wallet > [bold]{thresholds.trades_per_wallet:g}[/bold]  •  "
            f"avg trade USD < [bold]${thresholds.avg_trade_usd:g}[/bold]  •  "
            f"both-sides > [bold]{thresholds.both_sides_pct:g}%[/bold]  •  "
            f"median round-trip ratio ≥ [bold]{thresholds.round_trip_ratio:g}[/bold] "
            f"(≥3 round-trip wallets). "
            f"Flagged when ≥ [bold]{thresholds.flag_signal_count}[/bold] signals trip. "
            "[dim]'*' = wallet list was capped. "
            "Wash$ = 2·Σmin(buy,sell) for RT≥0.9 wallets / total volume.[/dim]",
            title="legend",
        )
    )

    if flagged:
        console.print()
        console.rule(f"Top suspect wallets per flagged market (top 5 each)")
        sub_cols = (
            ("#",        3,  "right"),
            ("Wallet",   44, "left"),
            ("Buy USD",  11, "right"),
            ("Sell USD", 11, "right"),
            ("Trades",   8,  "right"),
            ("RT",       6,  "right"),
        )

        def _sub_row(values: list[str], style: str = "") -> None:
            parts = []
            for (label, width, align), val in zip(sub_cols, values):
                v = str(val)
                if len(v) > width:
                    v = v[: width - 1] + "…"
                parts.append(v.rjust(width) if align == "right" else v.ljust(width))
            line = "  ".join(parts)
            if style:
                console.print(f"[{style}]{line}[/{style}]")
            else:
                console.print(line)

        for r in flagged[:20]:
            console.print()
            console.print(
                f"[bold red]» {_truncate(r.title or r.question_id, 100)}[/bold red]  "
                f"vol={_fmt_usd(r.volume_usd)}  trades={r.trades:,}  "
                f"both={r.both_sides_pct:.0f}%  medRT={r.median_round_trip_ratio:.2f}  "
                f"wash$/vol={r.wash_volume_share_pct:.0f}%"
            )
            _sub_row([c[0] for c in sub_cols], style="bold")
            _sub_row(["-" * c[1] for c in sub_cols])
            if not r.top_suspects:
                _sub_row(["-", "(no wallets met round-trip threshold)", "", "", "", ""])
                continue
            for j, w in enumerate(r.top_suspects[:5], start=1):
                _sub_row(
                    [
                        j,
                        w.address,
                        _fmt_usd(w.buy_usd),
                        _fmt_usd(w.sell_usd),
                        f"{w.trade_count:,}",
                        f"{w.round_trip_ratio:.3f}",
                    ]
                )

    _print_verdict(reports, thresholds, console, hours)


def _print_verdict(
    reports: list[MarketReport],
    thresholds: WashThresholds,
    console: Console,
    hours: float | None,
) -> None:
    total_markets = len(reports)
    flagged = [r for r in reports if r.flagged]
    total_volume = sum(r.volume_usd for r in reports)
    total_trades = sum(r.trades for r in reports)
    flagged_volume = sum(r.volume_usd for r in flagged)
    # Wash USD = 2 * Σ min(buy,sell) over RT>=0.9 wallets, summed across markets.
    total_wash_usd = sum(r.wash_volume_usd * 2 for r in reports)
    flagged_wash_usd = sum(r.wash_volume_usd * 2 for r in flagged)
    suspect_wallets: set[str] = set()
    for r in flagged:
        for w in r.top_suspects:
            suspect_wallets.add(w.address)

    wash_share = (total_wash_usd / total_volume * 100.0) if total_volume else 0.0
    flagged_share_of_vol = (flagged_volume / total_volume * 100.0) if total_volume else 0.0
    flagged_wash_share = (flagged_wash_usd / flagged_volume * 100.0) if flagged_volume else 0.0
    window_text = f"{hours:g}h (~{hours/24:.1f}d)" if hours else "the requested window"

    verdict_color = (
        "red" if wash_share >= 25 or len(flagged) / max(total_markets, 1) >= 0.25
        else "yellow" if wash_share >= 5 or flagged
        else "green"
    )

    body = (
        f"Analyzed [bold]{total_markets}[/bold] Polymarket markets over the last "
        f"[bold]{window_text}[/bold].\n"
        f"  • Total observed volume:   [bold]{_fmt_usd(total_volume)}[/bold] across "
        f"[bold]{total_trades:,}[/bold] trades\n"
        f"  • Flagged markets (≥{thresholds.flag_signal_count} signals): "
        f"[bold {verdict_color}]{len(flagged)} of {total_markets}[/bold {verdict_color}] "
        f"({len(flagged)/max(total_markets,1)*100:.0f}% of markets, "
        f"{flagged_share_of_vol:.0f}% of total volume = {_fmt_usd(flagged_volume)})\n"
        f"  • Estimated wash volume:   [bold {verdict_color}]{_fmt_usd(total_wash_usd)}[/bold {verdict_color}] "
        f"= [bold {verdict_color}]{wash_share:.1f}%[/bold {verdict_color}] of total observed volume\n"
        f"      └ inside flagged markets alone: {_fmt_usd(flagged_wash_usd)} "
        f"({flagged_wash_share:.0f}% of their volume)\n"
        f"  • Distinct wash-suspect wallets surfaced: [bold]{len(suspect_wallets)}[/bold]\n"
        "\n"
        "[dim]Wash volume = 2 · Σ min(buy_usd, sell_usd) over wallets with "
        "round-trip ratio ≥ 0.9 in each market — i.e. dollars that round-tripped "
        "through the same address. The factor of 2 counts both legs of the wash.[/dim]"
    )

    console.print()
    console.print(
        Panel(
            body,
            title=f"[bold {verdict_color}]Final verdict[/bold {verdict_color}]",
            border_style=verdict_color,
            expand=False,
        )
    )


_SIGNAL_SHORT = {
    "trades/wallet": "T/W>50",
    "avg_trade_usd": "avg<$5",
    "both_sides": "both>70%",
    "median_roundtrip": "RT>=0.9",
}


def _short_signal(s: str) -> str:
    for key, short in _SIGNAL_SHORT.items():
        if s.startswith(key):
            return short
    return s


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------


def _iso_since(hours: float) -> str:
    epoch = time.time() - hours * 3600
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Polymarket wash-trade detector via Bitquery.")
    p.add_argument("--hours", type=float, default=24.0, help="Lookback window in hours (default: 24, max ~168 = realtime retention).")
    p.add_argument("--top", type=int, default=20, help="How many top-volume markets to scan (default: 20).")
    p.add_argument("--question-id", type=str, default=None, help="Inspect a single market by Question.Id (skips top-markets discovery).")
    p.add_argument("--per-side-wallets", type=int, default=2000, help="Per-side wallet cap when fetching aggregates (default: 2000).")
    p.add_argument("--min-trades", type=int, default=20, help="Skip markets with fewer than this many trades in the window.")
    p.add_argument("--flag-min-signals", type=int, default=2, help="Mark a market as flagged when this many signals trip (default: 2).")
    p.add_argument("--json-out", type=str, default=None, help="Optional path to write the full report as JSON.")
    p.add_argument("--endpoint", type=str, default=None, help="Override Bitquery GraphQL endpoint.")
    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = _build_arg_parser().parse_args(argv)

    token = os.environ.get("BITQUERY_TOKEN", "").strip()
    endpoint = (
        args.endpoint
        or os.environ.get("BITQUERY_ENDPOINT", "").strip()
        or DEFAULT_ENDPOINT
    )

    console = Console(width=200, force_terminal=True, soft_wrap=False, highlight=False)
    try:
        client = BitqueryClient(token=token, endpoint=endpoint)
    except BitqueryError as exc:
        console.print(f"[red]{exc}[/red]")
        return 2

    thresholds = WashThresholds(flag_signal_count=args.flag_min_signals)
    since = _iso_since(args.hours)

    if args.question_id:
        markets_meta = [
            {
                "Trade": {"Prediction": {"Question": {"Id": args.question_id, "MarketId": "", "Title": ""}}},
                "volume_usd": 0,
                "trades": 0,
                "buyers": 0,
                "sellers": 0,
            }
        ]
        console.print(f"[cyan]Scanning single market[/cyan] {args.question_id} since {since}")
    else:
        console.print(
            f"[cyan]Discovering top {args.top} Polymarket markets by USD volume since {since}…[/cyan]"
        )
        data = client.query(
            TOP_MARKETS_QUERY,
            {"since": since, "limit": args.top},
        )
        markets_meta = (data.get("EVM") or {}).get("PredictionTrades") or []
        if not markets_meta:
            console.print("[yellow]No Polymarket markets found in window. Try a larger --hours value.[/yellow]")
            return 0
        markets_meta = [m for m in markets_meta if _to_int(m.get("trades")) >= args.min_trades]

    reports: list[MarketReport] = []
    for i, meta in enumerate(markets_meta, start=1):
        question = meta.get("Trade", {}).get("Prediction", {}).get("Question", {}) or {}
        qid = question.get("Id") or ""
        if not qid:
            continue
        title = (question.get("Title") or qid)[:80]
        console.print(f"  [{i}/{len(markets_meta)}] {title} — fetching wallet aggregates…")
        try:
            wallet_data = client.query(
                WALLET_AGG_QUERY,
                {"questionId": qid, "since": since, "perSide": args.per_side_wallets},
            )
        except BitqueryError as exc:
            console.print(f"    [red]wallet query failed:[/red] {exc}")
            continue
        evm = wallet_data.get("EVM") or {}
        report = analyze_market(meta, evm, per_side_cap=args.per_side_wallets, thresholds=thresholds)
        if args.question_id and report.trades == 0:
            # Recompute trades/volume from wallet aggregates (single-market mode had no meta totals).
            buys = sum(b["usd"] for b in (
                {
                    (((row.get("Trade") or {}).get("OutcomeTrade") or {}).get("Buyer") or "").lower(): {
                        "usd": _to_float(row.get("usd")),
                        "trades": _to_int(row.get("trade_count")),
                    }
                    for row in (evm.get("buyers") or [])
                }
            ).values())
            tcount = sum(_to_int(row.get("trade_count")) for row in (evm.get("buyers") or []))
            report.volume_usd = buys
            report.trades = tcount
        reports.append(report)

    reports.sort(key=lambda r: (r.flag_count, r.volume_usd), reverse=True)
    render_report(reports, thresholds, console, hours=args.hours)

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "since": since,
                    "thresholds": asdict(thresholds),
                    "markets": [asdict(r) for r in reports],
                },
                indent=2,
            )
        )
        console.print(f"[green]wrote[/green] {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
