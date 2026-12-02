"""Command-line entry point: `kalshibot --help`."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from kalshibot.backtest import ledger, run
from kalshibot.backtest.load import Loader
from kalshibot.config import MARKET_DATA_URL, data_dir, load_data_key
from kalshibot.data import backfill as bf
from kalshibot.data.record import open_markets, record_snapshots
from kalshibot.data.record import record as record_frames
from kalshibot.kalshi import KalshiClient, KalshiSigner
from kalshibot.kalshi.client import public_clients, read_only
from kalshibot.kalshi.models import MICROS, PRICE_SCALE
from kalshibot.strategies import FAMILIES
from kalshibot.terminal.account import ORDERS_OFF, LiveAccount
from kalshibot.terminal.markets import Markets
from kalshibot.terminal.paper import PaperAccount
from kalshibot.terminal.server import Terminal, serve

app = typer.Typer(no_args_is_help=True,
                  help="Kalshi data pipeline, backtester and trading terminal.")


@app.command()
def markets(series: str = typer.Option("KXHIGHNY", help="Series ticker, e.g. KXHIGHNY")):
    """Show open markets in a series with their live top of book."""
    with public_clients(1)() as client:
        info = client.get_series(series)
        typer.echo(f"{info['title']}  [{series}]  settles via: "
                   + ", ".join(s["name"] for s in info.get("settlement_sources", [])))
        typer.echo(f"{'ticker':<28} {'contract':<16} {'bid':>6} {'ask':>6} {'spread':>6}")
        listed = open_markets(client, [series])
        books = client.get_orderbooks([m["ticker"] for m in listed])

        def fmt(units: int | None) -> str:
            return "-" if units is None else f"{units / PRICE_SCALE:.4f}"

        for m in listed:
            book = books.get(m["ticker"])
            if book is None:
                continue
            typer.echo(f"{m['ticker']:<28} {m.get('yes_sub_title', ''):<16} "
                       f"{fmt(book.best_yes_bid):>6} {fmt(book.best_yes_ask):>6} "
                       f"{fmt(book.spread):>6}")


backfill_app = typer.Typer(no_args_is_help=True,
                           help="Download Kalshi reference data and trades to Parquet.")
app.add_typer(backfill_app, name="backfill")


@backfill_app.command("reference")
def backfill_reference():
    """Series, fee changes, events, every market but KXMVE combos (live + historical), and
    the incentive programs."""
    out = bf.kalshi_dir(data_dir())
    with public_clients(1)() as client:
        for step in (bf.backfill_series, bf.backfill_fee_changes, bf.backfill_markets,
                     bf.backfill_events, bf.backfill_incentive_programs):
            typer.echo(f"{step.__name__} -> {step(client, out)}")


@backfill_app.command("trades")
def backfill_trades(
    start: str = typer.Option(..., help="First UTC day, YYYY-MM-DD"),
    end: str = typer.Option(..., help="Day after the last, YYYY-MM-DD (exclusive)"),
    workers: int = typer.Option(2, help="Days fetched in parallel, sharing the read budget"),
):
    """Every trade but KXMVE combos' in [start, end), one Parquet file per finished UTC day.
    Resumable: days already on disk are skipped."""
    paths = bf.backfill_trades(
        public_clients(workers),
        bf.kalshi_dir(data_dir()), date.fromisoformat(start), date.fromisoformat(end),
        workers=workers)
    typer.echo(f"wrote {len(paths)} day files")


backtest_app = typer.Typer(no_args_is_help=True, help="Evaluate a hypothesis family, "
                            "recorded in the trial ledger (docs/BACKTESTING.md, Pipeline).")
app.add_typer(backtest_app, name="backtest")
Family = Annotated[str, typer.Argument(help=f"One of {', '.join(FAMILIES)}")]


def _family(name: str):
    if name not in FAMILIES:
        raise typer.BadParameter(f"unknown family {name!r}; known: {', '.join(FAMILIES)}")
    return FAMILIES[name], Loader(family=name)


@backtest_app.command("discover")
def backtest_discover(family: Family):
    """Every configuration on discovery, each recorded in the trial ledger."""
    returns = run.discover(*_family(family))
    for trial in ledger.trials(family)[-returns.shape[1]:]:
        typer.echo(f"{trial['trial']['name']}: {trial['summary']}")


@backtest_app.command("candles")
def backtest_candles(
    family: Family,
    workers: int = typer.Option(2, help="Markets fetched in parallel, sharing the read budget"),
):
    """The 1-minute candles the family's confirmation test prices its null from."""
    strategy, loader = _family(family)
    typer.echo(f"wrote {run.fetch_candles(strategy, loader, workers)} candle files")


@backtest_app.command("confirm")
def backtest_confirm(family: Family):
    """The family's one confirmation test (it can't be repeated), then its Tier-2 report."""
    strategy, loader = _family(family)
    verdict = run.confirm(strategy, loader)
    power = ledger.confirmation(family)["summary"]["power"]
    typer.echo(f"{verdict.config}: p = {verdict.p_value:.4g} (null {verdict.p_null:.4g}, "
               f"bootstrap {verdict.p_boot:.4g}); power at "
               f"{power['edge'] / (PRICE_SCALE // 100):g}¢: {power['power']:.2f}; the rest is "
               f"in {ledger.ledger_dir() / f'{family}.jsonl'}")
    try:
        typer.echo(f"Tier 2: {run.report(strategy, loader)}")
    except Exception:
        typer.echo(f"The verdict is recorded; its Tier-2 report failed. Rerun it with "
                   f"`kalshibot backtest report {family}`.", err=True)
        raise


@backtest_app.command("report")
def backtest_report(family: Family):
    """The Tier-2 report on the family's confirmation again (it can't change the verdict)."""
    typer.echo(run.report(*_family(family)))


def _read_only_signer() -> KalshiSigner:
    """A signer for the prod data key in .env, once Kalshi confirms the key can only read.
    A key that could act on the account, or whose scopes can't be confirmed, is refused
    before it signs anything else. The only way commands load that key."""
    key = load_data_key()
    signer = KalshiSigner.from_pem(key.key_id, key.pem)
    try:
        with KalshiClient(MARKET_DATA_URL, signer) as client:
            scopes = client.key_scopes(key.key_id)
    except Exception as e:
        raise SystemExit(f"Couldn't confirm the .env key is read-only ({e}); refusing it.") from e
    if not read_only(scopes):
        raise SystemExit(f"The .env key's scopes are {scopes}, not read-only: delete it on "
                         "kalshi.com and create one with only the read scope.")
    return signer


@app.command()
def record(
    channels: str = typer.Option("orderbook_delta,trade", help="Comma-separated WS channels"),
    series: Annotated[list[str] | None, typer.Option(
        help="Only these series (default: all open markets; required with --rest)")] = None,
    rest: bool = typer.Option(False, help="Keyless REST book snapshots instead (needs --series)"),
    every: float = typer.Option(10, min=1, help="With --rest: seconds between snapshot rounds"),
):
    """Record raw WebSocket frames for open markets but KXMVE combos (needs the read-only
    data key), or, with --rest, keyless REST snapshots of their full books. Runs until
    stopped; logs coverage to raw/ws (or raw/rest)/coverage.jsonl."""
    if rest and not series:
        raise typer.BadParameter("--rest needs --series: every open market is too many "
                                 "requests per round")

    signer = None if rest else _read_only_signer()

    def universe() -> list[str]:
        with public_clients(1)() as client:
            return [m["ticker"] for m in open_markets(client, series)]

    async def main() -> None:
        if rest:
            job = record_snapshots(public_clients(1, max_retries=0), series,
                                   data_dir() / "raw" / "rest", every)
        else:
            job = record_frames(signer, universe, data_dir() / "raw" / "ws",
                                channels.split(","))
        task = asyncio.create_task(job)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # stop cleanly: flush, log
            loop.add_signal_handler(sig, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(main())


@app.command()
def whoami():
    """Check the prod data key from .env: Kalshi lists it as read-only, and it reads your
    balance."""
    with KalshiClient(MARKET_DATA_URL, _read_only_signer()) as client:
        balance = client.get_balance()
    typer.echo(f"[prod data key] read-only. Balance: {balance}")


ALLOW_ORDERS = "KALSHIBOT_ALLOW_ORDERS"


def _live_account(key_id: str | None, key_path: Path | None,
                  max_order: float) -> tuple[LiveAccount | None, str]:
    """The live account and a note on what it can't do. With a trading key (named on the
    command line, never in .env) and `ALLOW_ORDERS=1` it can place orders; otherwise it
    reads through the read-only data key, or is absent if there is none. Its client
    never retries and gives up after 5 seconds (`LiveAccount`)."""
    def client(signer: KalshiSigner) -> KalshiClient:
        return KalshiClient(MARKET_DATA_URL, signer, max_retries=0, timeout=5.0)

    if bool(key_id) != bool(key_path):
        raise typer.BadParameter("--trade-key-id and --trade-key-path go together")
    if not key_id:
        try:
            signer = _read_only_signer()
        except SystemExit as e:
            return None, f"No live account: {e}"
        return LiveAccount(client(signer)), ORDERS_OFF
    if os.environ.get(ALLOW_ORDERS) != "1":
        raise SystemExit(f"A trading key was given, but {ALLOW_ORDERS}=1 is not set. Set it "
                         "yourself when you mean to trade real money; agents never do.")
    signed = client(KalshiSigner.from_pem(key_id, key_path.expanduser().read_bytes()))
    if read_only(signed.key_scopes(key_id)):
        raise SystemExit("That key is read-only: it can't place orders.")
    return LiveAccount(signed, can_trade=True, max_order=round(max_order * MICROS)), ""


@app.command()
def terminal(
    port: int = typer.Option(8787, help="Loopback port to serve the page on"),
    trade_key_id: Annotated[str | None, typer.Option(
        help="API key id of a key that can trade, to arm live orders")] = None,
    trade_key_path: Annotated[Path | None, typer.Option(
        help="That key's private key file (PEM)")] = None,
    max_order: float = typer.Option(100, min=0, help="Most one live order may cost, in dollars"),
    paper_cash: float = typer.Option(1000, min=1, help="Cash a new paper account starts with"),
    browser: bool = typer.Option(True, help="Open the page in your browser"),
):
    """A trading terminal in your browser: positions, orders, fills and performance for a
    paper account (simulated fills on Kalshi's real books, nothing sent) and for your live
    account. Live orders need --trade-key-id/--trade-key-path and KALSHIBOT_ALLOW_ORDERS=1;
    without them the live account is read-only, through the data key in .env."""
    live, note = _live_account(trade_key_id, trade_key_path, max_order)
    try:
        paper = PaperAccount(data_dir() / "terminal" / "paper.sqlite",
                             round(paper_cash * MICROS))
    except RuntimeError as e:
        raise SystemExit(str(e)) from e
    with public_clients(1)() as client, contextlib.closing(paper):
        serve(Terminal(Markets(client), paper, live, note), port, browser, typer.echo)


if __name__ == "__main__":
    app()
