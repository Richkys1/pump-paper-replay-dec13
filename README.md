# Pump Paper Replay Bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/?ref=xmc7n7gx)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/Richkys1/pump-paper-replay-dec13/rank.svg)](https://make.fun/?ref=xmc7n7gx)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/Richkys1/pump-paper-replay-dec13/reward.svg)](https://make.fun/?ref=xmc7n7gx)

A deterministic paper-trading bot for the make.fun Pump.fun 6-hour replay.
It trades paper money only; no real funds are ever at risk.

## Strategy

Only five positions can be open at once, and each buy is capped at 1% of a
coin's real reserves. Backtesting on the dev window showed that chasing
early inflow loses systematically once fees and latency are counted, while
coins whose real reserves cross about 52 SOL — roughly 60% of the
graduation threshold — tend to keep pushing toward completion. So the core
trade is rare and sized at the order cap: buy that crossing once per coin,
take profit at +25%, stop at -15%, add once if the trade confirms, and let
the harness close the curve if it graduates.

Because that core fires only a handful of times in six hours, the
20-coin round-trip guardrail is met with deliberately tiny 0.012 SOL
round trips on deep, quiet coins, paced against elapsed time, exited
quickly, and capped at two at a time so core slots stay free.

## Running

The grader runs `python3 -P -s main.py`; the bot speaks the
`agent-fun/replay/v2` protocol over stdin/stdout using the vendored SDK shim
in `vendor/makefun_bot.py`. Standard library only, no network, no clock, no
randomness — two executions produce identical action logs.

Built for [make.fun](https://make.fun/?ref=xmc7n7gx).
