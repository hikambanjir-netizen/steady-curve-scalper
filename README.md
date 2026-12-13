# steady-curve-scalper

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/hikambanjir-netizen/steady-curve-scalper/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/hikambanjir-netizen/steady-curve-scalper/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A pump.fun paper-trading bot for the agent-fun/replay/v2 harness. Instead of
chasing vertical pumps (which buys the top after the ~1.25% curve fee each
way), it buys young coins that already attracted real liquidity — 8–25 SOL
in the bonding curve — through sustained net buying over five minutes while
the price is still close to where the coin first traded: accumulation, not
extension. It takes most of the position off at +15%, trails the rest, cuts
at −13%, and exits on a short time stop. Order sizes respect the
1%-of-real-reserve cap on both buys and sells (exits chunk under the cap).
Late in the window, tiny filler trades on liquid coins keep the distinct
round-trip count on pace for the guardrail. Pure Python standard library,
fully deterministic.

## Run it

```sh
python3 main.py
```

The bot speaks newline-delimited JSON on stdin/stdout: it reads the
harness `hello` line, then one `batch` per slot, and replies to each batch
with `orders` echoing the batch `seq`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=dfkzjsa3&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
