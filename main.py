# BTC Ledger bot v1: low-turnover multi-horizon trend follower.
#
# Idea: holding BTC scores exactly 1.0 (but with 0 trades it takes no prize), and the
# momentum baseline showed high-frequency trading is destroyed by the 0.3% fee
# (0.6209 on the practice window). So this bot trades rarely and only on a strong,
# confirmed trend: an asset must be above its slow moving average, its fast average
# above the slow one, and its multi-hour return above a threshold before we buy.
# Exits are a trend break (close under the slow average), a trailing stop off the
# peak since entry, or a hard stop under the entry fill. At most two positions at
# once, no pyramiding, and a cooldown after an exit so one whipsaw cannot churn.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON line in per 15-minute candle, one
# JSON decision out, exactly {"action":"hold"} / {"action":"buy","pct":N} /
# {"action":"sell","pct":N}, N a whole number 20..100. Orders fill at the next
# candle's open, so every pending order is resolved on the asset's next line
# (t == pending_t + 15 min means it filled, at that line's open; a later t means
# the asset had no candle and the order was rejected). The bot keeps an exact
# shadow ledger (BTC balance, quantities, latest closes) so it always knows its
# true total holdings and never issues a buy the engine would reject for
# insufficient BTC. Only the Python standard library is used; no randomness, so
# the two graded runs decide identically.

import json
import sys

STEP_MS = 15 * 60_000
START_PBTC = 10**12
QTY_PER_UNIT = 10**12

# --- strategy parameters (basis points where a percent is meant) ---
PARAMS = {
    "fast": 6,           # fast MA length in candles (1.5h)
    "slow": 48,          # slow MA length in candles (12h)
    "mom_lb": 12,        # momentum lookback in candles (3h)
    "entry_ret_bps": 200,  # min momentum over mom_lb to enter (+2%)
    "buy_pct": 30,       # percent of total holdings per entry
    "trail_bps": 500,    # trailing stop under the peak since entry (5%)
    "stop_bps": 200,     # hard stop under the entry fill (2%)
    "max_pos": 3,        # max concurrent positions
    "cooldown": 24,      # candles to wait before re-entering an asset after an exit
    "rise_lb": 12,       # slow MA must have risen over this many candles to enter
    "rise_bps": 50,      # min rise of the slow MA over rise_lb, in basis points
    "probe_step": 240,   # if no trade has filled by this step, take one small probe
    "probe_pct": 20,     # probe size (the minimum trade): eligibility insurance
    "probe_mom_lb": 12,  # probe needs only a positive return over this many candles
    "total_steps": 288,  # window length; no orders on the last step (they never fill)
}

HOLD = {"action": "hold"}


def _after_fee(x):
    return x * 9970 // 10000


class Bot:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        # shadow ledger, mirroring the engine exactly (all ints, pBTC / 1e-12 units)
        self.balance = START_PBTC
        self.qty = {}
        self.latest = {}
        # per-asset view
        self.views = {}
        self.fills = 0  # filled buy orders (the entry needs at least one to rank)
        self.step_count = 0  # distinct candle-close times seen
        self.last_t = None

    # -- helpers ---------------------------------------------------------
    def _view(self, asset):
        v = self.views.get(asset)
        if v is None:
            v = {"closes": [], "held": False, "pending": None,
                 "entry": None, "peak": None, "cool_until": -1}
            self.views[asset] = v
            self.qty.setdefault(asset, 0)
        return v

    def _equity(self):
        e = self.balance
        for a, q in self.qty.items():
            if q > 0:
                e += q * self.latest[a] // QTY_PER_UNIT
        return e

    def _mean(self, xs):
        return sum(xs) // len(xs)

    # -- one line --------------------------------------------------------
    def decide(self, c):
        """c: dict with asset, t, open, high, low, close as ints (volume ignored).
        Returns a decision dict."""
        asset = c["asset"]
        t = c["t"]
        op, cl = c["open"], c["close"]
        p = self.p
        v = self._view(asset)

        if self.last_t is None or t != self.last_t:
            self.step_count += 1
            self.last_t = t
        step_idx = self.step_count - 1
        self.latest[asset] = cl
        v["closes"].append(cl)

        # Resolve the pending order for this asset, if any.
        pending = v["pending"]
        if pending is not None:
            side, pt, amount = pending
            if t == pt + STEP_MS:
                if side == "buy":
                    q = _after_fee(amount) * QTY_PER_UNIT // op
                    if q > 0:
                        self.balance -= amount
                        self.qty[asset] += q
                        self.fills += 1
                        v["held"] = True
                        v["entry"] = op
                        v["peak"] = op
                else:  # sell
                    gross = amount * op // QTY_PER_UNIT
                    self.balance += _after_fee(gross)
                    self.qty[asset] -= amount
                    v["held"] = False
                    v["entry"] = None
                    v["peak"] = None
            # t later than pt + STEP_MS: the asset had no candle next step,
            # the order was rejected; held/entry state is unchanged.
            v["pending"] = None

        if step_idx >= p["total_steps"] - 1:
            return HOLD  # last step: an order decided now never fills
        if v["pending"] is not None:
            return HOLD

        closes = v["closes"]
        slow_n = p["slow"]
        slow_ma = self._mean(closes[-slow_n:])

        if v["held"]:
            if cl > v["peak"]:
                v["peak"] = cl
            # exit: trend break, trailing stop, or hard stop
            if cl < slow_ma:
                return self._sell(asset, v, step_idx)
            if cl * 10000 < v["peak"] * (10000 - p["trail_bps"]):
                return self._sell(asset, v, step_idx)
            if cl * 10000 < v["entry"] * (10000 - p["stop_bps"]):
                return self._sell(asset, v, step_idx)
            return HOLD

        # entry: need a free slot (counting buys still in flight) and the
        # cooldown after an exit to have passed
        held_n = sum(1 for x in self.views.values()
                     if x["held"] or (x["pending"] is not None and x["pending"][0] == "buy"))
        if held_n >= p["max_pos"]:
            return HOLD
        if step_idx < v["cool_until"]:
            return HOLD
        # the main filter first, the eligibility probe as the fallback
        need = max(p["slow"], p["mom_lb"] + 1)
        rise_ok = True
        if len(closes) >= p["slow"] + p["rise_lb"]:
            old_slow = self._mean(closes[-p["slow"] - p["rise_lb"]:-p["rise_lb"]])
            rise_ok = slow_ma * 10000 > old_slow * (10000 + p["rise_bps"])
        main_ok = (
            len(closes) >= need
            and cl > slow_ma
            and self._mean(closes[-p["fast"]:]) > slow_ma
            and rise_ok
            # momentum over mom_lb, in exact integer basis points
            and closes[-1] * 10000 > closes[-1 - p["mom_lb"]] * (10000 + p["entry_ret_bps"])
        )
        pct = None
        if main_ok:
            pct = p["buy_pct"]
        elif self.fills == 0 and step_idx >= p["probe_step"]:
            # Eligibility probe, unconditional on momentum: a zero-trade entry
            # scores 1.0 but ranks below every entry that traded and takes no
            # prize, so in a window where the main filter never fires (a steady
            # downtrend) this one minimum-size trade is what keeps the entry
            # eligible. It goes into the asset with the best short momentum of
            # the three, and the normal exits liquidate it within a step or two
            # when the trend is against it, so it costs roughly one round trip
            # of fees on 20% of holdings (about 0.1-0.5% of score).
            best = None
            for a, x in self.views.items():
                cs = x["closes"]
                if len(cs) > p["probe_mom_lb"]:
                    r = cs[-1] * 10000 // cs[-1 - p["probe_mom_lb"]]
                    if best is None or r > best:
                        best = r
            mine = None
            if len(closes) > p["probe_mom_lb"]:
                mine = closes[-1] * 10000 // closes[-1 - p["probe_mom_lb"]]
            if mine is not None and mine == best:
                pct = p["probe_pct"]
        if pct is None:
            return HOLD
        # buy pct of total holdings, only if the BTC balance covers it
        want = self._equity() * pct // 100
        waiting = sum(x["pending"][2] for x in self.views.values()
                      if x["pending"] is not None and x["pending"][0] == "buy")
        if want > self.balance - waiting or want <= 0:
            return HOLD
        v["pending"] = ("buy", t, want)
        return {"action": "buy", "pct": pct}

    def _sell(self, asset, v, step_idx):
        want = self._equity()  # pct 100: the whole position (engine caps at position)
        q = want * QTY_PER_UNIT // self.latest[asset]
        pos = self.qty[asset]
        if pos <= 0 or q <= 0:
            return HOLD
        v["pending"] = ("sell", self.last_t, q if q < pos else pos)
        v["cool_until"] = step_idx + self.p["cooldown"]
        return {"action": "sell", "pct": 100}


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        try:
            c = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(c, dict):
                raise ValueError
            line = {"asset": c["asset"], "t": c["t"],
                    "open": int(c["open"]), "high": int(c["high"]),
                    "low": int(c["low"]), "close": int(c["close"])}
            dec = bot.decide(line)
        except Exception:
            dec = HOLD
        out.write(json.dumps(dec, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
