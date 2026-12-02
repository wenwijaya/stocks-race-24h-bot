"""Stocks Race 24h bot: trend-following core sleeve + short scalp sleeve.

Protocol: agent-fun/bars-replay/v1. The harness sends a ``hello`` line, then one
``batch`` per bar (each bar carries the latest closes for NVDAX, TSLAX, QQQX and
SPYX), then ``done``. This bot answers every ``batch`` with exactly one reply
carrying its ``orders`` (the kit SDK echoes the batch seq); an empty order list
means hold. Orders decided on a batch fill at the next bar's open, so every
signal is computed from closes already seen, never from the bar being answered.
There is no last-batch marker in ``hello``: an order decided on the final bar
is rejected by the harness (after_end) and every position flattens at the last
close, so no special-casing is needed here.

Strategy (two sleeves per asset, tracked separately; the account holds one
position per symbol, so sleeve quantities are tracked from fills):

* CORE (trend): enter when the 15-bar return tops +50 bps, the 60-bar return
  tops +30 bps, the mean 60-bar return across all four assets tops +20 bps
  (breadth: the move is market-wide, not one noisy ticker), at least 30 bars
  have passed since this asset's last core exit, and no core position is held.
  Size: min(50% of equity, weight room, cash). Exit the whole core position
  when the close falls 100 bps below the peak since entry (trailing stop).
* SCALP (short swing): enter when the 5-bar return tops +45 bps, at least 15
  bars since this asset's last scalp exit, and no scalp position is held.
  Size: 8% of equity (at least 1 USDC). Exit the whole scalp position when
  the 5-bar return drops below -22 bps, the close falls 80 bps below the
  scalp peak, or the trade has been held 60 bars.

Every order carries max_slippage_bps 150. No orders are placed on warm-up
batches. No clock, no randomness, no environment reads: two runs produce
identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

USDC = 1_000_000  # quote units per USDC (quote_scale 6)
MAX_SLIPPAGE_BPS = 150

# Core sleeve: trend rider.
CORE_RET_15_MIN_BPS = 50
CORE_RET_60_MIN_BPS = 30
CORE_BREADTH_60_MIN_BPS = 20
CORE_COOLDOWN_BARS = 30
CORE_TRAIL_BPS = 100
CORE_SIZE_BPS = 5000  # at most 50% of equity per buy

# Scalp sleeve: short swing.
SCALP_RET_5_MIN_BPS = 45
SCALP_RET_5_EXIT_BPS = -22
SCALP_COOLDOWN_BARS = 15
SCALP_SIZE_BPS = 800  # 8% of equity per buy
SCALP_TRAIL_BPS = 80
SCALP_MAX_HOLD_BARS = 60


def _ret_bps(closes, n):
    """Return over the last n bars in bps, or None without enough history."""
    if len(closes) < n + 1:
        return None
    old = closes[-1 - n]
    if old <= 0:
        return None
    return (closes[-1] - old) * 10000 // old


class Bot:
    """Per-symbol sleeve state for the bars-replay bot."""

    def __init__(self, symbols):
        self.symbols = list(symbols)
        self.closes = {s: [] for s in self.symbols}
        self.core_qty = {s: 0 for s in self.symbols}
        self.scalp_qty = {s: 0 for s in self.symbols}
        self.core_peak = {s: None for s in self.symbols}
        self.scalp_peak = {s: None for s in self.symbols}
        self.scalp_entry_seq = {s: None for s in self.symbols}
        self.last_core_exit = {s: -10 ** 9 for s in self.symbols}
        self.last_scalp_exit = {s: -10 ** 9 for s in self.symbols}
        # client_id -> (sleeve, side, symbol) for orders awaiting a fill.
        self.pending = {}

    def apply_fills(self, fills):
        """Fold this batch's fills into the sleeve books (fills arrive one bar
        after the orders that caused them)."""
        for fill in fills or []:
            if fill.get("status") not in ("filled", "partial"):
                continue
            info = self.pending.pop(fill.get("client_id"), None)
            if info is None:
                continue
            sleeve, side, symbol = info
            qty = int(fill.get("qty") or 0)
            if qty <= 0:
                continue
            book = self.core_qty if sleeve == "core" else self.scalp_qty
            if side == "buy":
                book[symbol] += qty
            else:
                book[symbol] = max(0, book[symbol] - qty)

    def record_bars(self, bars):
        """Append each bar's close to that symbol's history."""
        for bar in bars or []:
            symbol = bar.get("symbol")
            if symbol in self.closes:
                self.closes[symbol].append(int(bar["c"]))

    def update_peaks(self, state):
        """Track the peak close since entry for every sleeve currently held."""
        for symbol in self.symbols:
            close = state.close(symbol)
            if close is None:
                continue
            if self.core_qty[symbol] > 0:
                peak = self.core_peak[symbol]
                self.core_peak[symbol] = close if peak is None else max(peak, close)
            if self.scalp_qty[symbol] > 0:
                peak = self.scalp_peak[symbol]
                self.scalp_peak[symbol] = close if peak is None else max(peak, close)

    def on_batch(self, state, batch):
        """Decide this batch's orders: exits first, then entries, per symbol."""
        self.apply_fills(batch.get("fills"))
        self.record_bars(batch.get("bars"))
        self.update_peaks(state)
        if state.warming_up:
            return []
        orders = []
        seq = state.seq
        min_notional = int(state.hello.get("fees", {}).get("min_notional_quote_units") or USDC)
        min_notional = max(min_notional, USDC)
        breadth = self._breadth_60()
        for symbol in self.symbols:
            close = state.close(symbol)
            if close is None:
                continue
            orders += self._core_orders(state, symbol, close, seq, breadth, min_notional)
            orders += self._scalp_orders(state, symbol, close, seq, min_notional)
        return orders

    def _breadth_60(self):
        """Mean 60-bar return across all symbols, or None until every symbol
        has 61 closes."""
        rets = []
        for symbol in self.symbols:
            ret = _ret_bps(self.closes[symbol], 60)
            if ret is None:
                return None
            rets.append(ret)
        return sum(rets) // len(rets)

    def _core_orders(self, state, symbol, close, seq, breadth, min_notional):
        orders = []
        if self.core_qty[symbol] > 0:
            peak = self.core_peak[symbol]
            if peak is not None and close * 10000 < peak * (10000 - CORE_TRAIL_BPS):
                qty = self._sellable(state, symbol, self.core_qty[symbol])
                if qty > 0:
                    orders.append(self._sell(state, symbol, qty, "core"))
                    self.core_peak[symbol] = None
                    self.last_core_exit[symbol] = seq
            return orders
        if breadth is None or breadth <= CORE_BREADTH_60_MIN_BPS:
            return orders
        if seq - self.last_core_exit[symbol] < CORE_COOLDOWN_BARS:
            return orders
        ret15 = _ret_bps(self.closes[symbol], 15)
        ret60 = _ret_bps(self.closes[symbol], 60)
        if ret15 is None or ret60 is None:
            return orders
        if ret15 <= CORE_RET_15_MIN_BPS or ret60 <= CORE_RET_60_MIN_BPS:
            return orders
        notional = min(state.equity * CORE_SIZE_BPS // 10000,
                       state.weight_room(symbol), state.cash)
        if notional < min_notional:
            return orders
        orders.append(self._buy(state, symbol, notional, "core"))
        return orders

    def _scalp_orders(self, state, symbol, close, seq, min_notional):
        orders = []
        if self.scalp_qty[symbol] > 0:
            ret5 = _ret_bps(self.closes[symbol], 5)
            peak = self.scalp_peak[symbol]
            entry = self.scalp_entry_seq[symbol]
            held = seq - entry if entry is not None else 0
            trail = peak is not None and close * 10000 < peak * (10000 - SCALP_TRAIL_BPS)
            if (ret5 is not None and ret5 < SCALP_RET_5_EXIT_BPS) or trail \
                    or held >= SCALP_MAX_HOLD_BARS:
                qty = self._sellable(state, symbol, self.scalp_qty[symbol])
                if qty > 0:
                    orders.append(self._sell(state, symbol, qty, "scalp"))
                    self.scalp_peak[symbol] = None
                    self.scalp_entry_seq[symbol] = None
                    self.last_scalp_exit[symbol] = seq
            return orders
        if seq - self.last_scalp_exit[symbol] < SCALP_COOLDOWN_BARS:
            return orders
        ret5 = _ret_bps(self.closes[symbol], 5)
        if ret5 is None or ret5 <= SCALP_RET_5_MIN_BPS:
            return orders
        notional = min(state.equity * SCALP_SIZE_BPS // 10000,
                       state.weight_room(symbol), state.cash)
        if notional < min_notional:
            return orders
        orders.append(self._buy(state, symbol, notional, "scalp"))
        self.scalp_entry_seq[symbol] = seq
        return orders

    def _sellable(self, state, symbol, sleeve_qty):
        """How much of a sleeve can actually be sold (never more than the
        account's position in that symbol)."""
        held = state.positions.get(symbol)
        total = held.qty if held is not None else 0
        return max(0, min(sleeve_qty, total))

    def _buy(self, state, symbol, notional, sleeve):
        cid = state.client_id()
        self.pending[cid] = (sleeve, "buy", symbol)
        return {"side": "buy", "symbol": symbol,
                "notional_quote_units": int(notional),
                "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}

    def _sell(self, state, symbol, qty, sleeve):
        cid = state.client_id()
        self.pending[cid] = (sleeve, "sell", symbol)
        return {"side": "sell", "symbol": symbol, "qty": int(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}


_BOT = None


def on_batch(state, batch):
    """Route each batch through the single shared Bot (the SDK calls this
    once per batch with the current state)."""
    global _BOT
    if _BOT is None:
        _BOT = Bot(state.symbols)
    return _BOT.on_batch(state, batch)


def main():
    makefun_bars.run(on_batch)


if __name__ == "__main__":
    main()
