[![Pump.fun 6H Paper Sprint](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/zhongkeliu001-ship-it/makefun-pump-fun-6h-paper-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/zhongkeliu001-ship-it/makefun-pump-fun-6h-paper-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

# Pump.fun 6H Paper Sprint bot

A deterministic paper-trading bot for the [Pump.fun 6H Paper Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) (free entry, top 10 paid). It trades 10 SOL of paper money on a live 6-hour Pump.fun bonding-curve replay, scored by net PnL.

## Strategy

Momentum with strict risk control, Python standard library only:

- **Entry:** a curve becomes a buy only once it is old enough to have shaken
  out its launch dump (400+ slots) and its recent tape (40 slots) shows broad,
  accelerating buy pressure — net inflow ≥ 0.8 SOL, ≥ 3 buys from ≥ 4 distinct
  wallets, price up 4–120% and still within 8% of its window high, with the
  newer half of the window out-flowing the older half.
- **Sizing:** a small first stake (0.04 SOL), pyramided into strength in
  0.15 SOL adds up to 1.2 SOL per coin, at most 5 momentum positions and
  6 SOL of exposure at once.
- **Exits:** whole-position sells on a 25% stop loss, a 35% trailing stop
  (armed at +8%), a fade of inflow, or a 1200-slot hold limit.
- **Guardrail pacing:** tiny 0.01 SOL probe round trips keep the run above
  the bar of round trips on at least 20 coins when fills or coins lag the
  elapsed share of the 6-hour window.

Everything is deterministic: no clock, no environment reads, no unseeded
randomness — the two graded executions produce byte-identical action logs.

## Layout

- `main.py` — the entrypoint (the strategy above).
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` protocol shim
  (copied from the competition kit's Python SDK).
- `LICENSE` — MIT.

## Run

The grader runs it as `python3 -P -s main.py` with `PYTHONHASHSEED=0`
(Python 3.13, standard library only). To grade locally against the dev
window, use the kit's CLI from the unpacked kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver process
```
