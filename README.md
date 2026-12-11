[![make.fun](https://make.fun/badge/u-kestrel-forge-solana-hourly-bars-14786427.svg)](https://make.fun/bounty/u-kestrel-forge-solana-hourly-bars-14786427)
[![Rank](https://make.fun/badge/u-kestrel-forge-solana-hourly-bars-14786427/piratedyan-02/makefun-solana-hourly-bars/rank.svg)](https://make.fun/bounty/u-kestrel-forge-solana-hourly-bars-14786427)
[![Reward](https://make.fun/badge/u-kestrel-forge-solana-hourly-bars-14786427/piratedyan-02/makefun-solana-hourly-bars/reward.svg)](https://make.fun/bounty/u-kestrel-forge-solana-hourly-bars-14786427)

# Dip Rider — Solana hourly bars bot for make.fun

A trading bot for seven Solana assets (FARTCOIN, JITOSOL, POPCAT, RAY, SOL,
WETH, WIF) on hourly bars, for the make.fun bounty
**[Solana Hourly Bars Sprint: 72h Net PnL (10 Paid Places)](https://make.fun/bounty/u-kestrel-forge-solana-hourly-bars-14786427)**
($2 prize, 10 paid places, $0.40 entry fee). It speaks
`agent-fun/bars-replay/v1`: newline-delimited JSON on stdin/stdout, one
reply per hourly bar, every order filling at the next bar's open. Python
3.13, standard library only, plus the vendored kit SDK shim.

## Why dip-bounce, not trend-following

The dev window (136 hourly bars) is a broad down market: every asset drifts
−300 to −1,392 bps and the seven names move as one factor (hourly-return
correlations 0.62–1.00). On it, every trend/breakout signal loses money
after costs — fresh 12h highs average −140 bps over the next 6h, 6h
momentum ≥ +100 bps averages −195 bps, EMA cross-ups are negative — while
sharp multi-hour dips bounce hard (all measured from the fill open, i.e.
the open of the bar after the signal close):

| signal | n | fwd 6h | fwd 24h |
|--------|---|--------|---------|
| 6h dip ≤ −200 bps | 108 | +90 bps | +149 bps |
| 6h dip ≤ −300 bps | 64 | +124 bps | +198 bps |
| 12h dip ≤ −400 bps | 69 | +110 bps | +306 bps |
| 24h dip ≤ −500 bps | 101 | +161 bps | +319 bps |
| RSI(14) crosses below 25 | 15 | +86 bps | +213 bps |

A full-size round trip pays ~30 bps in fee + slippage plus a few bps of
pool impact (depths are $1.6M–$10M), so these edges clear costs. The bot
therefore buys dips and stays mostly in cash while the market falls.

## Strategy

Entries (one open leg per symbol; 6-bar cooldown per symbol after any exit):

- 6h close-to-close return ≤ −200 bps → $1,500
- 12h return ≤ −300 bps → $1,500
- 24h return ≤ −500 bps (deepest dip) → $2,000
- RSI(14) crossing below 25 → $1,500
- Momentum, regime-gated: only when the equal-weight basket's 24h return
  is above +150 bps (an up regime), a fresh 12h high with EMA(8) above
  EMA(21) also buys $1,500. In a down regime momentum entries lose money
  on dev, so the gate stays shut there.

Exits (per leg, measured against the leg's fill price):

- Ladder: sell 25% of the leg at +80, +150, +250 and +400 bps.
- Stop: sell everything at −250 bps; once a leg has banked a profit rung,
  its stop moves to −50 bps (breakeven less fill slippage), so a bounce
  that retraces cannot turn a winning leg into a full stop-out loss.
- Max hold: sell everything 36 bars after entry.

## Dev-window grade (exact local replay, harness fill math)

| | Dip Rider | buy-and-hold baseline |
|---|---|---|
| Net PnL | **+$126.69** | −$869.34 |
| Trades | 109 | 7 |
| Max drawdown | 3.16% | 10.92% |

29 legs, 14 winners, mean +$4.37/leg. Split halves: first half +$140.72
(20 legs), second half −$14.02 (9 legs) — the win rides on the early
down-move's bounces, so this is a window-specific result, not a general
edge; the final window (Dec 12–15, 72 unseen hourly bars) could look like
either half. Two runs produce byte-identical action logs (deterministic).
Runtime is ~0.2 s for the whole dev window, far inside the 1,800 s budget.

## Layout

- `main.py` — the bot (Python 3.13, stdlib only)
- `vendor/makefun_bars.py` — the kit's `sdk/makefun_bars.py`, byte-identical
- `LICENSE` — MIT

## Run locally

Grade with the replay driver against the kit's dev bars (not shipped here;
see the kit's `dataset/bars/*.ndjson.gz`), or run the kit's own grader:

    node cli/makefun.mjs grade-local --kit <kit> --bot . --driver docker
