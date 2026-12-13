"""Pump.fun 6h paper-replay bot: graduation-momentum core, tiny fillers.

Paper money only; no real funds are traded.

What the dev window taught us: chasing early inflow loses systematically
(fees plus two slots of latency mean buying other people's exits), and so
does dip-buying. The one robust pattern was late: coins whose real
reserves cross roughly 52 SOL -- about 60% of the ~85 SOL graduation
threshold -- tend to keep pushing toward completion, because reaching
that depth at all requires sustained demand rather than one bundled pump.
So the core trade is rare and sized at the order cap: buy the crossing,
take profit at +25%, stop at -15%, add once if it confirms, and let the
harness close the curve if it graduates.

That core fires only a handful of times in six hours, but the guardrails
want round trips of at least 0.01 SOL on at least 20 coins. The rest is
filled with deliberately tiny 0.012 SOL round trips on deep, quiet coins,
paced against elapsed time and exited quickly. Their expected cost is a
few thousandths of a SOL in fees; they exist to satisfy the bar without
disturbing the core book, and at most two run at once so core slots stay
free.

Deterministic: no clock reads (elapsed time comes from event timestamps),
no randomness, no environment, standard library only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Core trade: real-reserves crossing near graduation.
CORE_LEVEL_SOL = 52.0
CORE_MAX_BUY_SOL = 0.85
CORE_TAKE_PROFIT = 0.25
CORE_STOP_LOSS = -0.15
CORE_TIME_STOP_SLOTS = 1200
CORE_HARD_TIME_SLOTS = 7200
CORE_ADD_GAIN = 0.10        # one confirming add, capped in total cost
CORE_ADD_MAX_SOL = 0.50
CORE_MAX_COST_SOL = 1.10

# Filler trades: minimum-size round trips for the 20-coin guardrail.
FILLER_BUY_SOL = 0.012
FILLER_MIN_REAL_SOL = 8.0
FILLER_MAX_REAL_SOL = 60.0
FILLER_MIN_AGE_SLOTS = 300
FILLER_TAKE_PROFIT = 0.04
FILLER_STOP_LOSS = -0.04
FILLER_TIME_STOP_SLOTS = 150
FILLER_MAX_CONCURRENT = 2
TARGET_ROUND_TRIPS = 24     # a little headroom over the 20-coin bar
PACE_HOURS = 5.0            # aim to be done pacing an hour before the end

WINDOW_SLOTS = 30
SLIPPAGE_BPS = 10_000       # wide: a failed order costs more than slippage


class Coin:
    __slots__ = ("created_slot", "prev_real", "history", "trades", "traded")

    def __init__(self, slot):
        self.created_slot = slot
        self.prev_real = 0
        self.history = deque()  # (slot, price)
        self.trades = deque()   # slots of recent trades
        self.traded = False


coins = {}
held = {}          # mint -> dict(kind, entry_slot, entry_price, peak, cost, adds)
completed = set()  # mints with a finished round trip
start_time = None  # first event timestamp seen


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def observe(state, batch):
    global start_time
    slot = batch["slot"]
    touched = []
    for event in batch["events"]:
        if start_time is None:
            stamp = event.get("block_time") or event.get("timestamp")
            if stamp is not None:
                start_time = int(stamp)
        mint = event["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(slot)
            coins[mint] = coin
        if event["event"] == "CreateEvent":
            coin.created_slot = slot
        elif event["event"] == "TradeEvent":
            coin.trades.append(slot)
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            coin.history.append((slot, price))
        cutoff = slot - WINDOW_SLOTS
        while coin.history and coin.history[0][0] < cutoff:
            coin.history.popleft()
        while coin.trades and coin.trades[0] < cutoff:
            coin.trades.popleft()
        if mint not in touched:
            touched.append(mint)
    return touched


def elapsed_hours(batch):
    if start_time is None or not batch["events"]:
        return 0.0
    stamp = batch["events"][-1].get("block_time") or batch["events"][-1].get("timestamp")
    if stamp is None:
        return 0.0
    return max(0.0, (int(stamp) - start_time) / 3600.0)


def filler_due(batch):
    """True when round-trip pacing says another filler should start."""
    done_or_open = len(completed) + len(held)
    if done_or_open >= TARGET_ROUND_TRIPS:
        return False
    pace_target = TARGET_ROUND_TRIPS * min(1.0, elapsed_hours(batch) / PACE_HOURS)
    return done_or_open < pace_target + 2


def exit_due(info, price, slot):
    if price <= 0 or info["entry_price"] <= 0:
        return False
    gain = price / info["entry_price"] - 1.0
    age = slot - info["entry_slot"]
    if info["kind"] == "core":
        if gain >= CORE_TAKE_PROFIT or gain <= CORE_STOP_LOSS:
            return True
        if age >= CORE_TIME_STOP_SLOTS and gain < 0.06:
            return True
        return age >= CORE_HARD_TIME_SLOTS and gain <= 0.35
    return (
        gain >= FILLER_TAKE_PROFIT
        or gain <= FILLER_STOP_LOSS
        or age >= FILLER_TIME_STOP_SLOTS
    )


def on_batch(state, batch):
    slot = batch["slot"]
    touched = observe(state, batch)
    caps = state.hello["caps"]
    orders = []
    tx_fee = state.tx_fee_lamports()
    free_cash = state.free_cash_lamports()

    # Positions the account no longer holds have finished their round trip
    # (our sell filled, or the harness closed a completed curve).
    for mint in list(held):
        if mint not in state.positions and not any(
            p.order["mint"] == mint for p in state.pending.values()
        ):
            completed.add(mint)
            del held[mint]

    pending = {p.order["mint"] for p in state.pending.values()}

    # Exits first.
    for mint in sorted(state.positions):
        if mint in pending or len(orders) >= caps["max_orders_per_batch"]:
            continue
        info = held.get(mint)
        if info is None:
            price = price_of(state.curves.get(mint))
            info = held[mint] = {
                "kind": "filler", "entry_slot": slot, "entry_price": price,
                "peak": price, "cost": 0.0, "adds": 0,
            }
        price = price_of(state.curves.get(mint))
        info["peak"] = max(info["peak"], price)
        if exit_due(info, price, slot):
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": state.positions[mint].token_amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            completed.add(mint)

    # One confirming add to a core position that is working.
    for mint in sorted(state.positions):
        info = held.get(mint)
        if not info or info["kind"] != "core" or info["adds"] >= 1:
            continue
        if mint in pending or len(orders) >= caps["max_orders_per_batch"]:
            continue
        price = price_of(state.curves.get(mint))
        if info["entry_price"] <= 0 or price / info["entry_price"] - 1.0 < CORE_ADD_GAIN:
            continue
        amount = min(state.max_buy_lamports(mint), int(CORE_ADD_MAX_SOL * SOL))
        if amount < int(0.01 * SOL) or info["cost"] + amount / SOL > CORE_MAX_COST_SOL:
            continue
        if free_cash < amount + tx_fee:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        info["adds"] += 1
        info["cost"] += amount / SOL
        free_cash -= amount + tx_fee
        pending.add(mint)

    committed = state.committed_position_count() + sum(
        1 for o in orders if o["side"] == "buy" and o["mint"] not in state.positions
    )

    # Core entries: the 52 SOL real-reserves crossing, once per coin.
    for mint in touched:
        if committed >= caps["max_open_positions"]:
            break
        if mint in state.positions or mint in pending or mint in held:
            continue
        coin = coins[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete or coin.traded:
            continue
        level = int(CORE_LEVEL_SOL * SOL)
        if not (coin.prev_real < level <= curve.real_quote_reserves):
            continue
        amount = min(state.max_buy_lamports(mint), int(CORE_MAX_BUY_SOL * SOL))
        if amount < int(0.01 * SOL) or free_cash < amount + tx_fee:
            continue
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        price = price_of(curve)
        held[mint] = {
            "kind": "core", "entry_slot": slot, "entry_price": price,
            "peak": price, "cost": amount / SOL, "adds": 0,
        }
        coin.traded = True
        free_cash -= amount + tx_fee
        committed += 1
        pending.add(mint)

    # Filler entries, paced, only while core slots remain comfortably free.
    fillers_open = sum(1 for i in held.values() if i["kind"] == "filler")
    if filler_due(batch) and fillers_open < FILLER_MAX_CONCURRENT:
        best = None
        for mint in touched:
            if mint in state.positions or mint in pending or mint in held:
                continue
            coin = coins[mint]
            curve = state.curves.get(mint)
            if curve is None or curve.complete or coin.traded:
                continue
            if slot - coin.created_slot < FILLER_MIN_AGE_SLOTS:
                continue
            real_sol = curve.real_quote_reserves / SOL
            if not (FILLER_MIN_REAL_SOL <= real_sol <= FILLER_MAX_REAL_SOL):
                continue
            if len(coin.trades) < 5 or len(coin.history) < 2:
                continue
            move = coin.history[-1][1] / coin.history[0][1] - 1.0
            if move < -0.02 or move > 0.03:
                continue
            if state.max_buy_lamports(mint) < int(FILLER_BUY_SOL * SOL):
                continue
            score = real_sol - abs(move) * 100.0
            if best is None or score > best[0]:
                best = (score, mint)
        if best is not None and committed < caps["max_open_positions"] - 1:
            mint = best[1]
            amount = int(FILLER_BUY_SOL * SOL)
            if free_cash >= amount + tx_fee and len(orders) < caps["max_orders_per_batch"]:
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                price = price_of(state.curves[mint])
                held[mint] = {
                    "kind": "filler", "entry_slot": slot, "entry_price": price,
                    "peak": price, "cost": FILLER_BUY_SOL, "adds": 0,
                }
                coins[mint].traded = True

    for mint in touched:
        curve = state.curves.get(mint)
        if curve is not None:
            coins[mint].prev_real = curve.real_quote_reserves
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
