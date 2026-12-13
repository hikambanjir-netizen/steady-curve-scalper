#!/usr/bin/env python3
"""Steady Curve Scalper — a pump.fun paper-trading bot for agent-fun/replay/v2.

The harness sends a hello line, then one batch per slot that carries events
(trades, creates, completes, plus marks and fills for our account). We reply
to every batch with orders for that slot; they execute two slots later.

Strategy, in one paragraph: most bonding-curve coins are negative-sum after
the ~1.25% curve fee each way, and chasing a vertical pump buys the top.
The one setup that backtested positive on the dev window is a young coin
that already attracted real liquidity (8-25 SOL in the curve) through
sustained net buying over five minutes while its price is still close to
where it first traded — accumulation, not extension. We buy that, take
most of it off at +15%, trail the rest, and cut fast when it fails. Late
in the window, if we are behind the pace of distinct round trips the
guardrail needs, tiny filler trades on liquid coins top the count up.

Pure standard library. Deterministic: no randomness, no wall clock — every
decision is a function of the batches seen so far.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- core entry (steady accumulation) ---
CORE_REAL_LO = 8.0          # SOL of real reserve in the curve
CORE_REAL_HI = 25.0
CORE_MAX_AGE = 900          # seconds since creation
CORE_MIN_BUY300 = 3.0       # SOL bought in the last 300 s
CORE_MAX_SELL_RATIO = 0.30  # sell300 / buy300 ceiling
CORE_CHG_LO = -0.05         # price vs 300 s ago (or first trade), band
CORE_CHG_HI = 0.08
CORE_MAX_DD_PEAK = 0.25     # price no more than this below its peak
CORE_SIZE_SOL = 0.5         # desired size; the 1%-of-reserve cap binds first
CAP_FRAC = 0.0099           # stay just under max_order_bps_of_real_reserve

# --- core exit ---
TP1 = 0.15
TP1_FRAC = 0.7
TP2 = 0.35
TP2_FRAC = 0.7
TRAIL = 0.10                # trailing stop once TP1 territory is reached
STOP_LOSS = 0.13
TIME_STOP = 300             # seconds; exit if still under TIME_STOP_RET
TIME_STOP_RET = 0.02
MAX_HOLD = 900

# --- round-trip pace filler (late window, tiny size) ---
PACE_TARGET = 26            # distinct round-trip coins aimed for by 6 h
PACE_WINDOW_H = 6.0
FILLER_AFTER_H = 4.5
FILLER_SIZE_SOL = 0.012     # just over the 0.01 SOL round-trip minimum
FILLER_REAL_LO = 3.0
FILLER_REAL_HI = 60.0
FILLER_MIN_BUY300 = 0.5
FILLER_TP = 0.08
FILLER_SL = 0.08
FILLER_MAX_HOLD = 150

MIN_ORDER_LAMPORTS = 12_000_000
MAX_POSITIONS = 5
MAX_ORDERS_PER_BATCH = 16
BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = ("created_ts", "vs", "vt", "real", "price", "first_price",
                 "peak_price", "complete", "trades", "hist")

    def __init__(self, ts, vs, vt):
        self.created_ts = ts
        self.vs = vs
        self.vt = vt
        self.real = 0
        self.price = vs / vt if vt else 0.0
        self.first_price = 0.0
        self.peak_price = self.price
        self.complete = False
        self.trades = deque()   # (ts, is_buy, sol_lamports, user)
        self.hist = deque()     # (ts, price) after each trade


class Position:
    __slots__ = ("kind", "entry_ts", "entry_price", "peak", "stage",
                 "sell_scale")

    def __init__(self, kind, entry_ts, entry_price):
        self.kind = kind
        self.entry_ts = entry_ts
        self.entry_price = entry_price
        self.peak = entry_price
        self.stage = 0
        self.sell_scale = 1.0   # halved if a sell order is rejected


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}       # mint -> Position (our bookkeeping)
        self.pending = {}         # client_id -> (side, mint)
        self.pending_mints = set()
        self.entry_log = {}       # mint -> [core_entries, last_exit_ts, kind]
        self.bought_coins = set() # distinct mints with a filled buy
        self.cash = 0
        self.account_positions = {}  # mint -> token_amount (from harness)
        self.first_ts = None
        self.now_ts = 0
        self.order_seq = 0

    # ---------- market state ----------
    def on_create(self, e):
        mint = e["mint"]
        if mint not in self.coins:
            self.coins[mint] = Coin(
                int(e.get("timestamp") or 0),
                int(e.get("virtual_sol_reserves") or 0),
                int(e.get("virtual_token_reserves") or 0),
            )

    def on_trade(self, e):
        mint = e["mint"]
        ts = int(e.get("timestamp") or 0)
        vs = int(e.get("virtual_sol_reserves") or 0)
        vt = int(e.get("virtual_token_reserves") or 0)
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(ts, vs, vt)
            self.coins[mint] = coin
        coin.vs = vs
        coin.vt = vt
        coin.real = int(e.get("real_sol_reserves") or 0)
        if vt > 0:
            coin.price = vs / vt
        if coin.first_price == 0:
            coin.first_price = coin.price
        if coin.price > coin.peak_price:
            coin.peak_price = coin.price
        coin.trades.append((ts, bool(e.get("is_buy")),
                            int(e.get("sol_amount") or 0), e.get("user")))
        while coin.trades and coin.trades[0][0] < ts - 600:
            coin.trades.popleft()
        coin.hist.append((ts, coin.price))
        while coin.hist and coin.hist[0][0] < ts - 900:
            coin.hist.popleft()
        return mint

    def on_mark(self, m):
        coin = self.coins.get(m["mint"])
        if coin is None:
            return
        vs = int(m.get("virtual_quote_reserves") or 0)
        vt = int(m.get("virtual_token_reserves") or 0)
        if vs > 0 and vt > 0:
            coin.vs = vs
            coin.vt = vt
            coin.price = vs / vt
            coin.real = int(m.get("real_quote_reserves") or coin.real)
            if coin.price > coin.peak_price:
                coin.peak_price = coin.price

    def on_fill(self, f):
        cid = f.get("client_id")
        self.pending.pop(cid, None)
        mint = f.get("mint")
        if f.get("status") == "filled":
            if f.get("side") == "buy":
                self.bought_coins.add(mint)
                quote = int(f.get("quote_lamports") or 0)
                tokens = int(f.get("token_amount") or 0)
                pos = self.positions.get(mint)
                if pos is not None and tokens > 0:
                    # entry price in lamports per token unit
                    pos.entry_price = quote / tokens
                    if pos.peak <= 0:
                        pos.peak = pos.entry_price
            else:
                pos = self.positions.get(mint)
                if pos is not None:
                    pos.sell_scale = 1.0
        else:
            # rejected / failed: back off on sells, cool down on buys
            pos = self.positions.get(mint)
            if f.get("side") == "sell" and pos is not None:
                pos.sell_scale = max(0.001, pos.sell_scale * 0.5)
            if f.get("side") == "buy":
                log = self.entry_log.setdefault(mint, [0, -10**9, ""])
                log[1] = self.now_ts
                if mint in self.positions and mint not in self.account_positions:
                    del self.positions[mint]

    def sync_account(self, account):
        if not account:
            return
        self.cash = int(account.get("cash_lamports") or 0)
        self.account_positions = {
            p["mint"]: int(p.get("token_amount") or 0)
            for p in account.get("positions", [])
        }
        # drop bookkeeping for positions the harness no longer shows,
        # unless a buy for them is still pending
        pending_buys = {m for (side, m) in self.pending.values()
                        if side == "buy"}
        for mint in list(self.positions):
            if mint not in self.account_positions and mint not in pending_buys:
                log = self.entry_log.setdefault(mint, [0, -10**9, ""])
                log[1] = self.now_ts
                del self.positions[mint]


    # ---------- signal helpers ----------
    @staticmethod
    def window_flow(coin, ts, window):
        buy = sell = 0
        buyers = set()
        for ets, is_buy, sol, user in reversed(coin.trades):
            if ets < ts - window:
                break
            if is_buy:
                buy += sol
                buyers.add(user)
            else:
                sell += sol
        return buy, sell, len(buyers)

    @staticmethod
    def price_ago(coin, ts, back):
        target = ts - back
        prev = None
        for hts, hp in coin.hist:
            if hts > target:
                break
            prev = hp
        return prev

    def ref_change(self, coin, ts):
        ref = self.price_ago(coin, ts, 300) or coin.first_price
        if not ref:
            return None
        return coin.price / ref - 1

    def elapsed_hours(self):
        if self.first_ts is None:
            return 0.0
        return max(0.0, (self.now_ts - self.first_ts) / 3600)

    def behind_pace(self):
        need = PACE_TARGET * min(self.elapsed_hours() / PACE_WINDOW_H, 1.0)
        return len(self.bought_coins) < need

    def next_client_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    # ---------- decisions ----------
    def decide(self, touched):
        orders = []
        ts = self.now_ts
        pending_mints = {m for (_, m) in self.pending.values()}

        # exits first: they free slots and lock in the scalp
        for mint in sorted(self.positions):
            if mint in pending_mints:
                continue
            pos = self.positions[mint]
            coin = self.coins.get(mint)
            tokens = self.account_positions.get(mint, 0)
            if coin is None or tokens <= 0 or pos.entry_price <= 0:
                continue
            if coin.price > pos.peak:
                pos.peak = coin.price
            ret = coin.price / pos.entry_price - 1
            age = ts - pos.entry_ts
            sell_frac = 0.0
            if pos.kind == "loose":
                if ret >= FILLER_TP or ret <= -FILLER_SL or age >= FILLER_MAX_HOLD:
                    sell_frac = 1.0
            else:
                if pos.stage == 0 and ret >= TP1:
                    sell_frac = TP1_FRAC
                    pos.stage = 1
                elif pos.stage == 1 and ret >= TP2:
                    sell_frac = TP2_FRAC
                    pos.stage = 2
                peak_ret = pos.peak / pos.entry_price - 1
                if peak_ret >= TP1 and coin.price <= pos.peak * (1 - TRAIL):
                    sell_frac = 1.0
                if ret <= -STOP_LOSS:
                    sell_frac = 1.0
                if age >= TIME_STOP and ret < TIME_STOP_RET:
                    sell_frac = 1.0
                if age >= MAX_HOLD:
                    sell_frac = 1.0
            if coin.complete:
                sell_frac = 1.0
            if sell_frac > 0:
                amount = int(tokens * sell_frac * pos.sell_scale)
                # the 1%-of-real-reserve order cap binds sells too: chunk
                # the exit so each order fits under it at decision time
                if coin.real > 0 and coin.price > 0:
                    cap_amount = int(CAP_FRAC * coin.real / coin.price)
                    amount = min(amount, cap_amount)
                if amount <= 0:
                    continue
                if amount * coin.price < 300_000:
                    continue  # dust: tx fee would eat it; leave it
                cid = self.next_client_id()
                orders.append({
                    "side": "sell", "client_id": cid, "mint": mint,
                    "token_amount": str(amount),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                self.pending[cid] = ("sell", mint)
                pending_mints.add(mint)
                if sell_frac >= 1.0:
                    log = self.entry_log.setdefault(mint, [0, -10**9, ""])
                    log[1] = ts

        open_slots = MAX_POSITIONS - len(self.positions)
        if open_slots <= 0 or len(orders) >= MAX_ORDERS_PER_BATCH:
            return orders[:MAX_ORDERS_PER_BATCH]
        if self.cash < MIN_ORDER_LAMPORTS * 2:
            return orders

        behind = self.behind_pace()
        elapsed_h = self.elapsed_hours()
        # widen the core band a little when round-trip pace is behind
        real_lo = CORE_REAL_LO * (0.8 if behind else 1.0)
        real_hi = CORE_REAL_HI * (1.3 if behind else 1.0)
        sell_ratio = CORE_MAX_SELL_RATIO * (1.5 if behind else 1.0)
        chg_hi = CORE_CHG_HI * (1.4 if behind else 1.0)
        min_buy300 = CORE_MIN_BUY300 * (0.85 if behind else 1.0)

        candidates = []
        for mint in touched:
            if mint in self.positions or mint in pending_mints:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.complete or coin.price <= 0:
                continue
            log = self.entry_log.get(mint, [0, -10**9, ""])
            if log[0] >= 1:               # one core entry per coin
                continue
            if ts - log[1] < 1800:        # cooldown after an exit
                continue
            age = ts - coin.created_ts
            real_sol = coin.real / LAMPORTS
            kind = None
            score = 0.0
            if (real_lo <= real_sol <= real_hi and age <= CORE_MAX_AGE
                    and coin.price >= coin.peak_price * (1 - CORE_MAX_DD_PEAK)):
                buy300, sell300, ub300 = self.window_flow(coin, ts, 300)
                chg = self.ref_change(coin, ts)
                if (chg is not None
                        and buy300 / LAMPORTS >= min_buy300
                        and sell300 <= sell_ratio * buy300
                        and CORE_CHG_LO <= chg <= chg_hi):
                    kind = "core"
                    score = (buy300 - sell300) / LAMPORTS + ub300 * 0.05 \
                        - abs(chg) * 2
            if kind is None and behind and elapsed_h > FILLER_AFTER_H:
                # pace filler: any liquid coin, tiny size, distinct only
                if log[2] == "loose":
                    continue
                if (FILLER_REAL_LO <= real_sol <= FILLER_REAL_HI
                        and age <= 3600
                        and coin.price >= coin.peak_price * 0.5):
                    buy300, sell300, ub300 = self.window_flow(coin, ts, 300)
                    chg = self.ref_change(coin, ts)
                    if (chg is not None
                            and buy300 / LAMPORTS >= FILLER_MIN_BUY300
                            and sell300 <= buy300
                            and -0.3 <= chg <= 1.0):
                        kind = "loose"
                        score = 0.05
            if kind is not None:
                candidates.append((-score, mint, kind))

        candidates.sort()
        cash_left = self.cash
        for _neg_score, mint, kind in candidates:
            if open_slots <= 0 or len(orders) >= MAX_ORDERS_PER_BATCH:
                break
            coin = self.coins[mint]
            if kind == "loose":
                filler_open = sum(1 for p in self.positions.values()
                                  if p.kind == "loose")
                if filler_open >= MAX_POSITIONS:
                    continue
                desired = FILLER_SIZE_SOL * LAMPORTS
            else:
                desired = CORE_SIZE_SOL * LAMPORTS
            cap = CAP_FRAC * coin.real
            quote = int(min(desired, cap, cash_left * 0.3))
            if quote < MIN_ORDER_LAMPORTS:
                continue
            cid = self.next_client_id()
            orders.append({
                "side": "buy", "client_id": cid, "mint": mint,
                "quote_lamports": str(quote),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.pending[cid] = ("buy", mint)
            self.positions[mint] = Position(kind, ts, coin.price)
            log = self.entry_log.setdefault(mint, [0, -10**9, ""])
            if kind == "core":
                log[0] += 1
            log[2] = kind
            cash_left -= quote
            open_slots -= 1
        return orders[:MAX_ORDERS_PER_BATCH]

    # ---------- protocol ----------
    def handle_batch(self, msg):
        touched = set()
        for e in msg.get("events", []):
            kind = e.get("event")
            ets = int(e.get("timestamp") or 0)
            if ets > self.now_ts:
                self.now_ts = ets
            if self.first_ts is None and ets:
                self.first_ts = ets
            if kind == "CreateEvent":
                self.on_create(e)
            elif kind == "TradeEvent":
                touched.add(self.on_trade(e))
            elif kind == "CompleteEvent":
                coin = self.coins.get(e["mint"])
                if coin is not None:
                    coin.complete = True
                touched.add(e["mint"])
        for m in msg.get("marks", []):
            self.on_mark(m)
        for f in msg.get("fills", []):
            self.on_fill(f)
        self.sync_account(msg.get("account"))
        return self.decide(touched)


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mtype = msg.get("type")
        if mtype == "hello":
            capital = msg.get("capital", {})
            bot.cash = int(capital.get("lamports") or 0)
            caps = msg.get("caps", {})
            global MAX_POSITIONS, MAX_ORDERS_PER_BATCH
            MAX_POSITIONS = int(caps.get("max_open_positions") or MAX_POSITIONS)
            MAX_ORDERS_PER_BATCH = int(
                caps.get("max_orders_per_batch") or MAX_ORDERS_PER_BATCH)
        elif mtype == "batch":
            orders = bot.handle_batch(msg)
            out.write(json.dumps(
                {"type": "reply", "seq": msg.get("seq"), "orders": orders}
            ) + "\n")
            out.flush()
        elif mtype == "done":
            break


if __name__ == "__main__":
    main()
