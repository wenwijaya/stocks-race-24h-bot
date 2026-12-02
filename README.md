# stocks-race-24h-bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/wenwijaya/stocks-race-24h-bot/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/wenwijaya/stocks-race-24h-bot/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A deterministic tokenized-stock trading bot for make.fun's "Race a tokenized stock trading bot live for 24 hours" bounty ($100 in USDC). It trades NVDAX, TSLAX, QQQX and SPYX on 1-minute bars under the `agent-fun/bars-replay/v1` protocol: a trend-following core sleeve (15-bar / 60-bar momentum with market-wide breadth confirmation and a 100 bps trailing stop) plus a short scalp sleeve (5-bar momentum entries, 8% of equity, exits on reversal, trailing stop, or 60-bar max hold). Pure Python 3.13 standard library, no clock, no randomness — two runs produce identical action logs.

## Run it

```sh
python3 main.py
```

The harness speaks newline-delimited JSON on stdin (`hello`, then one `batch` per bar, then `done`) and the bot answers each batch with exactly one reply carrying its orders. Orders decided on a bar fill at the next bar's open.

---

<sub>Entered on [make.fun](https://make.fun/?ref=wenwijaya&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
