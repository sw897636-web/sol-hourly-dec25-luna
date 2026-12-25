# sol-hourly-dec25-luna

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/sw897636-web/sol-hourly-dec25-luna/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/sw897636-web/sol-hourly-dec25-luna/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A deterministic hourly paper-trading bot for the make.fun
[Hourly SOL/USDC Paper Trading Challenge (Dec 25)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc),
speaking the `agent-fun/bars-replay/v1` line protocol on stdin/stdout.
Pure Python 3.13 standard library, no network, no randomness, no clock.

## Strategy: breadth-gated pullback momentum

Cash is the default position. The bot only opens longs when market
breadth confirms a move — most of the seven assets (FARTCOIN,
JITOSOL, POPCAT, RAY, SOL, WETH, WIF) trending or turning up
together — and it stands aside during market-wide air pockets.
Within that gate it takes two shapes: a trend pullback (an
established 24-bar uptrend resting a few percent below its high)
and a capitulation rebound (a deep 24-bar drawdown that has started
turning up with the rest of the board). Names are ranked by relative
strength and drawdown depth; buying strength at the high itself is
deliberately not a shape. At most three positions, each
volatility-sized to roughly 12–22% of equity, safely under the 25%
single-name cap.

Exits protect the result rather than chase it: a hard stop, a trailing
give-back stop once a trade has run, a take-profit, a trend-break exit,
and time stops for dead money. Consecutive losing exits and equity
drawdown automatically shrink new position size. A late-window fallback
loosens the gate at half size so the minimum-trades guardrail is met
even in a flat final window.

## Run

The grader runs `python3 main.py` and feeds it hello/batch lines;
each batch gets exactly one JSON reply line with its orders.
