"""Dip Rider: multi-asset dip-bounce bot for the Solana hourly bars sprint.

Strategy (written from scratch for this competition; no baseline code copied):
  The seven Solana assets move as one factor (hourly-return correlations
  0.62-1.00 on the dev window) and the dev window is a broad down market in
  which every trend/breakout signal loses money after costs, while sharp
  multi-hour dips bounce hard: 6h dips <= -200 bps average +90 bps over the
  next 6h and +148 bps over 24h (from the fill open); 12h dips <= -400 bps
  average +110 bps over 6h; 24h dips <= -500 bps average +161 bps over 6h.
  So this bot buys dips, not breakouts, and exits on a laddered profit
  ladder with a hard stop, so it is mostly in cash while the market falls
  and only holds through rebounds.

  Entries (one open leg per symbol; a leg is decided on a bar's close and
  fills at the next bar's open, so every edge below is measured from the
  fill open):
    - 6h close-to-close return <= -200 bps  -> $1,500
    - 12h return <= -300 bps                -> $1,500
    - 24h return <= -500 bps (deepest dip)  -> $2,000
    - RSI(14) crossing below 25             -> $1,500
    - Momentum, regime-gated: only when the equal-weight basket's 24h
      return is above +150 bps (an up regime), a fresh 12h high with
      EMA(8) above EMA(21) also buys $1,500. In a down regime momentum
      entries lose money on dev, so the gate stays shut there.
  A 6-bar cooldown per symbol follows any exit, so a stopped-out leg is
  not re-bought into the same falling knife.

  Exits (per leg, measured against the leg's fill price):
    - Ladder: sell 25% of the leg at +80, +150, +250 and +400 bps.
    - Stop: sell everything at -250 bps.
    - Max hold: sell everything 36 bars after entry.
  All decisions are pure functions of the bars seen so far (integer
  prices and ratios only); no clock, no environment, no randomness, so
  two runs produce byte-identical action logs.

  Caps respected: at most 25% of equity per position (the harness's
  max_weight_bps), min notional $1, at most 10 open positions, at most
  16 orders per reply, max_slippage_bps wide (10,000) so a stop always
  executes even after a gap move.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

MAX_SLIP = 10_000
ENTRY_STD = 1_500_000_000    # $1,500 in quote units (1 USDC = 1,000,000)
ENTRY_DEEP = 2_000_000_000   # $2,000
RUNGS = (80, 150, 250, 400)  # ladder rungs in bps over the fill price
RUNG_FRACTION = 25           # percent of the leg's original qty per rung
STOP_BPS = -250
MAX_HOLD_BARS = 36
COOLDOWN_BARS = 6
ENTRY_CUTOFF_SEQ = 10 ** 9   # no cutoff: legs complete within ~6-12 bars anyway
DIP_6H = -200
DIP_12H = -300
DIP_24H = -500
RSI_OVERSOLD = 25
REGIME_BASKET_24H = 150      # basket 24h return (bps) above which momentum may enter


def bps_return(new, old):
    """Log return in bps between two positive prices (float, deterministic)."""
    return int(round(10000.0 * math.log(new / old)))


class SymbolState:
    def __init__(self):
        self.closes = []        # raw integer closes, oldest first
        self.ema8 = None
        self.ema21 = None
        self.rsi = None         # latest RSI(14), None until 15 closes
        self.prev_rsi = None    # RSI(14) as of the previous bar
        self._avg_gain = None
        self._avg_loss = None
        self.leg = None         # dict: entry_price, entry_seq, orig_qty, sold_qty, rung
        self.cooldown_until = -1

    def update(self, close):
        prev = self.closes[-1] if self.closes else None
        self.closes.append(close)
        if self.ema8 is None:
            self.ema8 = float(close)
            self.ema21 = float(close)
        else:
            self.ema8 = close * (2.0 / 9.0) + self.ema8 * (7.0 / 9.0)
            self.ema21 = close * (2.0 / 22.0) + self.ema21 * (20.0 / 22.0)
        if prev is not None:
            change = close - prev
            gain = float(change) if change > 0 else 0.0
            loss = float(-change) if change < 0 else 0.0
            if self._avg_gain is None:
                self._gains = getattr(self, "_gains", [])
                self._gains.append((gain, loss))
                if len(self._gains) == 14:
                    self._avg_gain = sum(g for g, _ in self._gains) / 14.0
                    self._avg_loss = sum(l for _, l in self._gains) / 14.0
                    self.prev_rsi = self.rsi
                    self.rsi = 100.0 if self._avg_loss == 0 else 100.0 - 100.0 / (1.0 + self._avg_gain / self._avg_loss)
            else:
                self._avg_gain = (self._avg_gain * 13.0 + gain) / 14.0
                self._avg_loss = (self._avg_loss * 13.0 + loss) / 14.0
                self.prev_rsi = self.rsi
                self.rsi = 100.0 if self._avg_loss == 0 else 100.0 - 100.0 / (1.0 + self._avg_gain / self._avg_loss)

    def ret_bps(self, n):
        """Close-to-close log return over the last n bars, in bps, or None."""
        if len(self.closes) <= n:
            return None
        return bps_return(self.closes[-1], self.closes[-1 - n])

    def fresh_high(self, n):
        """Close above every close of the previous n bars."""
        if len(self.closes) <= n:
            return False
        c = self.closes[-1]
        return all(c > x for x in self.closes[-1 - n:-1])


class Bot:
    def __init__(self):
        self.symbols = {}

    def state_for(self, symbol):
        st = self.symbols.get(symbol)
        if st is None:
            st = SymbolState()
            self.symbols[symbol] = st
        return st

    def on_batch(self, state, batch):
        # 1. Fold in the fills this batch carries (they resolved at this bar's open).
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            sym = fill["symbol"]
            st = self.state_for(sym)
            qty = int(fill["qty"])
            if fill["side"] == "buy":
                st.leg = {
                    "entry_price": int(fill["price"]),
                    "entry_seq": state.seq,
                    "orig_qty": qty,
                    "sold_qty": 0,
                    "rung": 0,
                    "stop_bps": STOP_BPS,
                }
            elif st.leg is not None:
                st.leg["sold_qty"] += qty
                # Once a leg has banked a profit rung, its stop moves to
                # breakeven (less a small buffer for fill slippage), so a
                # bounce that retraces cannot turn a winning leg into a
                # full -250 bps loser on the remaining size.
                st.leg["stop_bps"] = -50
                if st.leg["sold_qty"] >= st.leg["orig_qty"]:
                    st.leg = None
                    st.cooldown_until = state.seq + COOLDOWN_BARS

        # 2. Update indicators with this batch's bars.
        for bar in batch.get("bars", []):
            self.state_for(bar["symbol"]).update(int(bar["c"]))

        orders = []
        cash_left = state.cash  # buys of this reply may spend at most this
        equity = state.equity

        # Basket 24h return (equal-weight mean over symbols with history).
        rets24 = []
        for sym, st in self.symbols.items():
            r = st.ret_bps(24)
            if r is not None:
                rets24.append(r)
        basket24 = sum(rets24) / len(rets24) if rets24 else None
        up_regime = basket24 is not None and basket24 > REGIME_BASKET_24H

        # 3. Exits first (one sell per symbol per batch; stop beats max-hold beats rung).
        for sym in sorted(self.symbols):
            st = self.symbols[sym]
            leg = st.leg
            if leg is None:
                continue
            holding = state.positions.get(sym)
            if holding is None or holding.qty <= 0:
                continue
            close = state.close(sym)
            if close is None:
                continue
            gain = (close * 10000) // leg["entry_price"] - 10000
            remaining = holding.qty
            sell_qty = 0
            if gain <= leg["stop_bps"] or state.seq - leg["entry_seq"] >= MAX_HOLD_BARS:
                sell_qty = remaining
            elif leg["rung"] < len(RUNGS) and gain >= RUNGS[leg["rung"]]:
                sell_qty = leg["orig_qty"] * RUNG_FRACTION // 100
                if leg["rung"] == len(RUNGS) - 1:
                    sell_qty = remaining
                sell_qty = min(sell_qty, remaining)
                leg["rung"] += 1
            if sell_qty > 0:
                # A sell below $1 is rejected unless it empties the position.
                if sell_qty < remaining and state.value(sym, sell_qty) < 1_000_000:
                    continue
                orders.append({"side": "sell", "symbol": sym, "qty": sell_qty,
                               "max_slippage_bps": MAX_SLIP})

        # 4. Entries, strongest dip first so the best signals get the cash.
        if state.seq <= ENTRY_CUTOFF_SEQ and not state.warming_up:
            candidates = []
            for sym in sorted(self.symbols):
                st = self.symbols[sym]
                if st.leg is not None:
                    continue
                if state.seq < st.cooldown_until:
                    continue
                if state.positions.get(sym) is not None:
                    continue
                close = state.close(sym)
                if close is None:
                    continue
                r6 = st.ret_bps(6)
                r12 = st.ret_bps(12)
                r24 = st.ret_bps(24)
                size = 0
                strength = 0
                if r24 is not None and r24 <= DIP_24H:
                    size = ENTRY_DEEP
                    strength = -r24
                elif r12 is not None and r12 <= DIP_12H:
                    size = ENTRY_STD
                    strength = -r12
                elif r6 is not None and r6 <= DIP_6H:
                    size = ENTRY_STD
                    strength = -r6
                elif st.rsi is not None and st.rsi < RSI_OVERSOLD:
                    # RSI(14) crossed below 25 on this bar.
                    if st.prev_rsi is not None and st.prev_rsi >= RSI_OVERSOLD:
                        size = ENTRY_STD
                        strength = 1000 + (RSI_OVERSOLD - int(st.rsi))
                elif up_regime and st.fresh_high(12) and st.ema8 > st.ema21:
                    size = ENTRY_STD
                    strength = 500
                if size:
                    candidates.append((strength, sym, size))
            candidates.sort(reverse=True)
            for _strength, sym, size in candidates:
                room = state.hello["caps"]["max_weight_bps"] * equity // 10000
                size = min(size, room, cash_left)
                if size < 1_000_000:
                    continue
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": size, "max_slippage_bps": MAX_SLIP})
                cash_left -= size
                if len(orders) >= state.hello["caps"]["max_orders_per_bar"]:
                    break
        return orders

BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
