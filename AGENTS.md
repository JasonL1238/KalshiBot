# KalshiBot: agent guide

What the project is: [README.md](README.md). Each `CLAUDE.md` is a symlink to the
`AGENTS.md` beside it, so edit only `AGENTS.md`. The repo assumes macOS or Linux.

## Rules

1. Never list an AI agent as author or co-author of a commit or PR. That means no
   `Co-authored-by` AI lines, `Claude-Session` lines, or "Generated with" lines.
   `.githooks/commit-msg` strips them and refuses AI author identities
   (patterns in `.githooks/ai-*.txt`).
2. Ignore engineering time and cost. Quality comes first.
3. Don't duplicate. Improve the existing module or doc instead of adding a parallel
   one, and delete whatever becomes dead. Each fact has one home. Agent docs link to
   `docs/` and never restate results.
4. Before working in a directory listed in the map, read its `AGENTS.md`. When you
   finish, update it. A new directory with its own conventions gets an `AGENTS.md`
   plus `ln -s AGENTS.md CLAUDE.md`, linked from its parent.
5. Every commit-sized step gets two independent adversarial reviews, one for
   correctness/rigor and one for leanness/structure. Fix material findings and
   re-review, up to 3 rounds, then escalate to the user.
6. Use subagents only when they save time or context, never for small tasks.
7. Agents never place orders, on demo or prod. Order commands are for the user to run:
   the terminal sends live orders only with `KALSHIBOT_ALLOW_ORDERS=1`, which
   `.claude/settings.json` denies to agents' shells.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
git config core.hooksPath .githooks     # once per clone
pytest -q && ruff check .               # `data` tests skip without DATA_DIR/raw
```

For parallel work in a git worktree, give the worktree its own venv and set `DATA_DIR`
to the main checkout's absolute `data/` path.

## Map

| Path | What |
|------|------|
| `src/kalshibot/cli.py` | `kalshibot` command (typer) |
| `src/kalshibot/config.py` | Env settings, `data_dir()`, API hosts |
| [src/kalshibot/kalshi/](src/kalshibot/kalshi/AGENTS.md) | Exchange API: signing, REST, WebSocket, fees, order book |
| [src/kalshibot/data/](src/kalshibot/data/AGENTS.md) | Data pipeline: backfill and recording |
| [src/kalshibot/strategies/](src/kalshibot/strategies/AGENTS.md) | Strategies the backtester runs |
| [src/kalshibot/backtest/](src/kalshibot/backtest/AGENTS.md) | Backtester: calendar, point-in-time loader, runner, fills, engines, validation |
| [src/kalshibot/terminal/](src/kalshibot/terminal/AGENTS.md) | Trading terminal: paper and live accounts, accounting, the local page |
| `tests/` | pytest, one folder per package; `test_repo_hygiene.py` checks attribution, the doc tree, ignores, declared dependencies, append-only ledgers, and layering |
| `ledger/` | Trial ledger, append-only |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Plan of record |
| [docs/RESEARCH.md](docs/RESEARCH.md) | Venue and API facts |
| [docs/STRATEGIES.md](docs/STRATEGIES.md) | Hypotheses and verdicts |
| [docs/BACKTESTING.md](docs/BACKTESTING.md) | Backtest and validation method, research calendar |

`data/` is gitignored. Kalshi's developer agreement forbids redistributing its data.
