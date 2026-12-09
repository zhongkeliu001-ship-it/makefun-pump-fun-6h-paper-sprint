[![Pump.fun 6H Paper Sprint](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/zhongkeliu001-ship-it/makefun-pump-fun-6h-paper-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/zhongkeliu001-ship-it/makefun-pump-fun-6h-paper-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

# Pump.fun 6H Paper Sprint bot

A deterministic paper-trading bot for the [Pump.fun 6H Paper Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) (free entry, top 10 paid). It trades 10 SOL of paper money on a live 6-hour Pump.fun bonding-curve replay, scored by net PnL.

## Strategy

Hot-launch sniper with a wide stop, Python standard library only:

- **Entry:** buy only in the first 10 slots after creation, and only launches
  that are already hot — at least 8 trades seen, creator bought 0.1–2.5 SOL
  in the create slot and has not sold, real reserves 1–30 SOL, at least one
  non-creator buyer, others have not sold more than they bought, and net
  flow over the last 10 slots is not negative.
- **Sizing:** 0.3 SOL per coin (each reply still capped at 1% of real
  reserves), at most 5 positions open.
- **Exits:** whole-position sells at +20% take-profit, at −50%, after 300
  slots held, or the moment the creator sells while held. Losers are cut
  by the hold limit, not by a tight stop — early volatility shakes tight
  stops out for nothing.
- **Guardrail pacing:** tiny 0.01 SOL probe round trips keep the run above
  the bar of round trips on at least 20 coins when coins lag the elapsed
  share of the 6-hour window (the sniper itself normally trades ~90 coins,
  so this rarely fires).

Parameters were chosen on the dev window with the kit's own simulator
(`baselines/pilot/sniper/tools/grid.ts`), preferring flat regions over
single best cells: the winning region is broad (TP 15–20%, SL 40–100% all
tie, hold 300–600 all tie, both window halves positive). Dev-window score:
about +0.62 SOL net PnL, max drawdown ~0.02, guardrails met.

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
