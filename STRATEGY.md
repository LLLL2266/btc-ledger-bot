# STRATEGY.md — BTC Ledger bot v1

## Idea in one line

Hold BTC by default and only buy an altcoin when its uptrend against BTC is
confirmed on several horizons at once; exit on a trend break, a trailing stop,
or a hard stop — and never trade often enough for the 0.3% fee to matter.

## Why

- Holding BTC scores exactly 1.0000 but with zero trades it ranks below every
  entry that traded and takes no prize, so the bot must trade at least once.
- The momentum baseline (buy 20% on every up candle, sell 100% on every down
  candle) scored 0.6209 on the practice window with 440 trades: high-frequency
  trading is destroyed by the 0.3% fee and by whipsaw.
- The practice window itself was flat for two days, then alts rallied ~+9%
  against BTC in the last day. Buy-and-hold of a single alt scored 1.026–1.069
  there — but with no exit rule it would give most of it back if the final
  window (2026-12-11 → 12-14, unseen) runs the other way.

## Entry (main filter)

For each asset, on each 15-minute candle close:

1. The close is above its 48-candle (12h) slow moving average.
2. The 6-candle (1.5h) fast average is above the slow average.
3. The slow average itself has risen at least 0.5% over the last 12 candles —
   in a flat market the averages sit still and every crossover is a whipsaw.
4. The 12-candle (3h) return is above +2%.

When all four hold, buy **30% of total holdings**. At most three positions at
once (counting buys still waiting to fill), no pyramiding, and a 24-candle
cooldown before re-entering an asset after an exit.

## Exit

While holding an asset, sell 100% (the whole position) when any of these is true:

- **Trend break:** the close falls under the 48-candle slow average.
- **Trailing stop:** the close falls 5% under the highest close since entry.
- **Hard stop:** the close falls 2% under the entry fill price.

## Eligibility probe

If no trade has filled by step 240 (48 candles left) the main filter has never
fired — typically a steady downtrend. The bot then buys the minimum 20% of the
asset with the best 12-candle return. A zero-trade entry would be ineligible
for prizes, so this one small trade keeps the entry ranked; the normal exits
liquidate it within a step or two when the trend is against it, so it costs
roughly one round trip of fees on 20% of holdings (about 0.1–0.5% of score).
On the practice window the probe never fires (the main filter trades first).

## Bookkeeping that keeps the bot in lockstep

- Orders fill at the *next* candle's open, so the bot tracks one pending order
  per asset: if the asset's next line closes exactly 15 minutes later the order
  filled at that line's open (that open is the entry price); if the next line is
  later, the asset had no candle and the order was rejected.
- The bot keeps an exact shadow ledger (BTC balance, quantities, latest closes,
  all integer pBTC) mirroring the engine, so it always knows its true total
  holdings and never issues a buy the engine would reject for insufficient BTC.
- No orders on the last step (they never fill).
- Only the Python standard library, no randomness, all arithmetic in exact
  integers — the two graded runs decide identically.

## Parameters

| parameter | value |
|---|---|
| fast MA / slow MA / momentum lookback | 6 / 48 / 12 candles |
| min 12-candle return to enter | +2% |
| min slow-MA rise over 12 candles | +0.5% |
| buy size / max positions | 30% of holdings / 3 |
| trailing stop / hard stop | 5% / 2% |
| re-entry cooldown | 24 candles |
| eligibility probe | step 240, 20%, best 12-candle return |

## Practice-window result (grade-local, process driver)

- **Score 1.0276 BTC** (final 1.0463 BTC, worst drawdown 1.79%, 3 trades,
  0 rejected, 864/864 lines answered)
- Baselines on the same window: momentum 0.6209 (440 trades), hold 1.0000
  (0 trades, ineligible), buy-and-hold ETH 1.0689 / SOL 1.0261 / RAY 1.0404.

## Robustness (offline replica of the engine, calibrated to reproduce the
## momentum baseline exactly: 0.6209 / 0.7880 / 21.20% / 440 trades)

- Practice window: 1.0276.
- Sign-flipped returns (a steady downtrend with the same volatility): 0.9992
  with 2 trades — the probe fires, the position is stopped out at once.
- Returns shuffled with two fixed seeds (trend destroyed): 0.9890 / 1.0013.

The parameter surface is flat around the chosen values (neighbouring settings
score within ~0.005 on the practice window), so the result is not a sharp
overfit peak. The main risk is the final window itself: it is a different
three days, and a sustained alt sell-off would leave the bot near 1.0 with
only the probe trade, while a sustained rally would leave it below a plain
buy-and-hold — that is the deliberate price of the drawdown protection.

## Limits

- The bot never sees its balance, the window end, or the other assets' future
  candles; it only uses the lines it has already been sent.
- No network, no files, no state between runs; it exits on end of input.
