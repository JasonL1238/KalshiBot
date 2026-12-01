# Strategies

Hypothesis families, their status and the designs awaiting a decision. Method:
[BACKTESTING.md](BACKTESTING.md). Venue facts: [RESEARCH.md](RESEARCH.md).

No family has a verdict; verdicts come only from the pre-registered gauntlet. Every
number below marked **exploratory** was cut after looking: it decides what to build, not
whether it works. Discovery figures are what the makers who traded earned, in cents a
contract held to settlement net of today's maker fee, each print weighted by
min(contracts, 50) unless marked "by contract", with the standard error in brackets
(clustered by event; in elections by settlement day). A new resting quote would not earn
them: in mentions a mechanical two-sided quote lost 1.0 against +3.1. Scripts and
outputs are under `data/exploration/` (local only).

## Families

m = 12 places (BACKTESTING step 5); all are taken, so a new family needs a ruling that
changes m.

| H | Family | Status | Outside evidence |
|---|--------|--------|------------------|
| H1 | Favorite–longshot, as taker | Withdrawn 2026-10-20 (below) | Contracts ≤10¢ lose >60%, above ~70¢ earn a little after fees, weaker in 2025 ([Bürgi, Deng & Whelan](https://www.karlwhelan.com/Papers/Kalshi.pdf)) |
| H2 | Single-name maker premium, held to settlement | Scoped: NO bids at YES 30–70¢ behind the touch, pulled when VPIN runs high; mentions design below | Over 72M trades makers gained ~1.1% and takers lost it; the gap turned in makers' favour when pros arrived in 2024 ([Becker](https://www.jbecker.dev/research/prediction-market-microstructure)); ~1.9¢ a contract in single-name markets, all in markets settling NO; VPIN ≳ 0.9 predicts maker losses ([Bartlett & O'Hara](https://law.stanford.edu/publications/adverse-selection-in-prediction-markets-evidence-from-kalshi/), data to 2026-03-11) |
| H3 | Coherence / ladder arbitrage | Scoped: ladder or two-team sums past $1, KXBTCD vs KXBTC ranges, as taker legs | Bucket mids can sum above $1 ([RESEARCH §2](RESEARCH.md)) |
| H4 | Crypto taker lag against spot | Scoped: lag against Coinbase/Kraken for BRTI, latency a registered parameter; likely loses to speed | Short crypto contracts are digital options on the settlement index ([RESEARCH §1](RESEARCH.md)) |
| H5 | Weather forecast model | Scoped, forward: predict the temperature distribution (EMOS, NGBoost, quantile GBM), map to buckets, score by CRPS/Brier against the market; a maker variant lost in every cell (−2.2 to −0.1¢ a fill) | Market beats NBM by ~10% RMSE ([Crosier 2026](https://arxiv.org/html/2609.23969)); NBM added nothing beyond the 10 AM price ([study](https://github.com/Nemesis-0/weather-prediction-market)) |
| H6 | Releases → markets still open | Dropped 2026-10-14 (~12 releases a year) | |
| H7 | Polymarket ↔ Kalshi | Not scoped | ~6% of events overlap (unsourced) |
| H8 | Deep resting bids that catch sweeps | v2 parked 2026-10-19 (below) | Thin flow pays liquidity providers ([Handa & Schwartz 1996](https://ideas.repec.org/a/bla/jfinan/v51y1996i5p1835-61.html)); against it, H2's permanent impact |
| H9 | Decided outcomes, externally triggered | Scoped: buy the decided side at ≤99¢ after an external trigger; NFL games traded ~160 s past the whistle, sub-99¢ gone in ~30 s; one loss erases ~100 wins; check null and power at 97–99.9¢ first | None |
| H10 | In-play sports cross-market lag | Scoped, low priority: take stale lines after a moneyline jump; only the first ~2 s beat the fee | TV runs ~19 s behind play ([Streaming Media](https://www.streamingmedia.com/Articles/Post/Blog/Why-the-Gap-Between-the-Game-and-Your-Screen-Is-a-Business-Problem-173844.aspx)); pros have an official feed ([RESEARCH §1](RESEARCH.md)) |
| H11 | Crypto market making on recorded books | Scoped, forward: touch quotes on hourly/15-min crypto (no maker fee); makers filled within ~1 s of a spot jump lost 5–8¢; needs books, queue models, round trips | Makers get fee cuts and liquidity rewards ([RESEARCH §1](RESEARCH.md)) |
| H12 | Sports lines and props vs consensus | Design below | A de-vigged consensus beat single books until they limited accounts ([Kaunitz et al. 2017](https://arxiv.org/abs/1710.02824)); rating models trail the sharp price ([Clegg & Cartlidge 2025](https://arxiv.org/html/2510.20454v1)); against it, beating the closing line by 5% earned 0.2% in 3,670 NBA games ([Whelan 2026](https://www.karlwhelan.com/?p=2595)); Kalshi's NFL margins match FanDuel's and DraftKings' ([RotoWire](https://www.rotowire.com/article/kalshi-fan-duel-draftkings-prediction-market-nfl-week-10-pricing-134248)); we found no comparison of its lines or props |
| — | Elections | Designs below; need a place | Prices sit too close to 50%: on Intrade, where locked capital erased the profit at a 15–25% discount rate ([Page & Clemen 2013](https://people.duke.edu/~clemen/bio/Published%20Papers/45.PredictionMarkets-Page&Clemen-EJ-2013.pdf)), and on Kalshi ([Le 2026](https://arxiv.org/abs/2602.19520), half its variation noise). But no partisan bias ([Zitzewitz 2026](https://www.nber.org/papers/w35846)), and on the 2026 midterm eve Kalshi matched or beat the public models race by race in the House but trailed them in the Senate and on chamber control ([FiftyPlusOne](https://blog.fiftyplusone.news/p/fiftyplusone-first-among-forecasters)); all 19 of its losing favourites were Republicans ([Walker](https://lucidate.substack.com/p/we-audited-kalshis-98)) |

## Designs awaiting your pick

### H12 on lines and props before the start
- **Markets.** As maker, where makers pay nothing: spreads, totals, team totals and
  player props, quoted before the start and pulled at it. Where makers pay (NFL, NCAAF,
  NBA and NCAAMB lines), 1¢-wide quotes fail the cost test (maker fee 0.44¢ at 50¢).
- **Model.** One engine for every league: a mean plus a scoring distribution (Poisson
  or Skellam in goals and runs, normal in points, negative binomial for player counts).
  First version: the mean from Kalshi's own game-winner price and most liquid rung, so
  it tests ladder coherence (H3). Full version (H12): the mean from a de-vigged
  sportsbook consensus.
- **Exploratory lead, weak.** Discovery makers earned +2.4 (0.7)¢ in spreads, +1.9 (0.4)
  in totals and +2.5 (0.7) in props against +0.7 (0.2) in game winners, but by
  contract +0.7 (0.9), +1.0 (0.7) and +0.8 (0.6) against +0.5 (0.2): the excess sat in
  small prints. Positive by contract:
  NCAAMB totals in Nov 2025 (+2.4 (0.7), 581 games) and MLB lines from Sep 2025 (40–43
  games). MLB, NBA and NHL winners sat 0.8–1.1¢ from the de-vigged ESPN BET close (not a
  sharp book): nothing there.
- **Needs** a sportsbook odds feed with history for the full version (ROADMAP, You),
  game start times (no as-listed column gives them), and recorded books.

### Elections: the near-certain side
- **Mechanism.** Buy the favourite and hold to settlement: H9 with a slow trigger after
  the vote, H1's mechanism before it. Each half is a new forward registration.
- **Exploratory lead, weak.** Taker contracts at ≥85¢ earned +2.5 (0.6)¢ before fees, by
  contract, but two election nights hold 94% of contracts and count as one draw each; on
  the other 106 settlement days +1.3 (0.9), or +0.2 (1.5) with prints capped at 50. Kept
  to calendar months starting ≤45 days before settlement (97 days, 15M contracts; a cut
  chosen after looking): +2.1 (0.8), or +1.7 (1.5) capped. Trades before and after the
  vote are not separated.
- **Risks.** Election days move together; at 95¢ one loss erases ~20 wins; race winners
  now settle within hours, so less discount may be left.
- **Needs** each event's vote and call dates, then one `backtest discover` per half.

### Elections: polls to a distribution
- **Markets.** Margin, seat and turnout ladders and thin race winners, US and abroad.
- **Model.** House-effect-corrected poll average, a fundamentals prior and historical
  poll error, simulated jointly; the count replaces it after polls close. Open code:
  [Economist us-potus-model](https://github.com/TheEconomist/us-potus-model),
  [midterms-2026](https://github.com/axel5o5/midterms-2026).
- **Lead.** None of ours (international winners: +1.7 (1.3), −0.3 by contract).
- **Needs** a place in m and a forward test: ~20–25 election days in 2027 (estimated).

### Crypto ladders priced from options
- **Markets.** KXBTCY and KXETHY year-end ladders (no fee) as taker or maker; hourly and
  daily ladders as maker.
- **Model.** Bucket probabilities from Deribit option marks.
- **Lead.** One snapshot (2026-11-30): KXBTCY prices a wider year-end distribution than
  Deribit (P(< $50k) 14.2–15.9¢ against 10.9¢).
- **Needs** a history of Deribit marks; the year-end ladder alone is one draw a year.

### H2 in mention markets
- Resting NO bids in Mentions (1.4M contracts a day), priced from a term's base rate by
  speaker and event type. Exploratory: a mechanical NO bid at the last-hit price earned
  +4.6 (1.1)¢ where a two-sided quote lost. Needs one `backtest discover` run.

### Nowcast and quote in data-settled weeklies
- Quote around the nowcast of counts that accrue through the week (KXTRUTHSOCIAL,
  shipping transits, KXTSAW) or indices from published inputs. Liquidity rewards pay
  most per dollar here (an estimated 1–5% of resting bids a day at 250 contracts a side,
  in one snapshot, before any loss on fills). Exploratory: KXTSAW +2.6 (1.0)¢,
  KXNETFLIXRANKSHOW +4.3 (1.5)¢; nothing in approval or gas. Needs a forward test (most
  series began in 2026).

Left out: lower-tier tennis (no outside price; 56 of 68 integrity alerts in 2025 were at
Challenger or men's ITF level) and e-sports (no outside price), big-league winners and
liquid US races (priced within costs), anything in play (speed), futures and 2028
nominee longshots (long locked capital, few draws), election-night trading, fee-free
longshot selling, combo quoting.

## Closed

### H1 favorite–longshot (withdrawn 2026-10-20)
Nine taker configurations (NO at YES ≤ 3–20¢, YES at ≥ 80–95¢; one contract at the
day's first print past the threshold; 15-day hold; `min_edge` 0.5¢); code at 6707a5f.
Discovery (`ledger/H1.jsonl`): every configuration lost net of fees, from −0.20¢ to
−2.32¢ a position; the NO side was +0.2 to +0.6¢ before fees. Independent rebuilds
matched. Withdrawn on those losses before its forward test.

### H8 v2 deep bids (parked 2026-10-19)
`strategies/deep_bids.py`: while a game winner is live, a one-contract NO bid 20¢ under
each team market's last trade, requoted every 10 s, in MLB, NCAAMB, NHL and WNBA (leagues
fixed at registration, user ruling 2026-10-15); `min_edge` 3¢. Discovery
(`ledger/H8.jsonl`): 2,704 fills, +7.2¢ a fill net. Forward counts (2026-10-01..13, no
outcomes read) argue it may no longer work: game-winner deep sweeps fell to 0.48× the
same days of 2025 (MLB 0.49×, NHL 0.28×), and fills where the other team market fell
≥10¢ around the fill (−4.0¢ each in discovery, a split found after looking) rose to 75%
of fills from 38%. If each kind kept its discovery edge, which the counts can't test,
that projects about +0.2¢ a fill (fragile: +1.0 to +2.5¢ under neighbouring
definitions, +0.9¢ weighted by the forward league mix, +4.5¢ under another). Parked, not
registered, so H8's confirmation is unspent; the information-only run declared for
forward days through 2026-11-25 hasn't been run. A v3 that pulls bids when the other
market moves needs cancel latency Tier 1 can't model.

## Disclosures for registration

- One exploration saw the October 2025 payrolls outcome: a family trading
  KXPAYROLLS-25OCT excludes it from its confirmation.
- September 2026 crypto volumes were read outside the loader (H4, H11).
- H8's forward gate counts and v2 checks read forward-day prices and the other market's
  moves around fills (a coarse markout).
- The fee and sports/elections studies read forward prices, counts and live books, no
  outcomes: the tape of 2026-10-01..19, and snapshots of 2026-11-30 (books, incentive
  programs, KXBTCY quotes against Deribit) and 2026-12-01 (quotes, volume, open
  interest).
- Outside studies read use Kalshi data to 2026-11-13.
- Bartlett & O'Hara (Kalshi data to 2026-03-11) inform H1's mechanism, H2 and H8, so S_h
  = 2026-03-12 for all three (`calendar.STUDY_END`): why H1 was registered forward, and
  likely leaving H2 and H8 to forward tests.
- H8's gate counted sweeps on forward days without reading outcomes (user ruling
  2026-10-14).
- H4: Synth's 15-minute BTC report (data to Aug 2026) is known and not used; if it
  were, H4 would go forward.
