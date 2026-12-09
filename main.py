"""Momentum paper-trading bot for the Pump.fun 6H Paper Sprint.

Strategy in one paragraph: watch every new bonding curve's tape of recorded
trades; buy a small first stake only once a curve is old enough to have shaken
out its launch dump and its recent tape shows broad, accelerating buy pressure
with the price rising but still near its window high; then pyramid into
strength (add while the price keeps stepping up and the position is in profit)
up to a fixed stake per coin, and exit whole on a stop loss, a trailing stop,
a fade of inflow, or a hold-time limit. A pacing probe keeps the run above
the guardrail bar (round trips of at least 0.01 SOL on at least 20 coins):
when fills or coins lag the elapsed share of the 6-hour window, it opens a
tiny probe round trip on a liquid curve it does not already hold.

Deterministic by construction: no clock, no environment reads, no unseeded
randomness; iteration only over insertion-ordered dicts fed by the batch
stream, and sets are used for membership tests only. Standard library only.

Runs under the kit's agent-fun/replay/v2 protocol via vendor/makefun_bot.py;
the grader runs it as ``python3 -P -s main.py`` with ``PYTHONHASHSEED=0``.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAM = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal -----------------------------------------------------------
WINDOW = 40            # entry lookback, in slots
MIN_NET_SOL = 0.8      # net SOL inflow (buys minus sells) over the window
MIN_BUYS = 3           # buy trades in the window
MIN_BUYERS = 4         # distinct buying wallets in the window
MIN_UP = 0.04          # price rise over the window, minus 1
MAX_UP = 1.20          # skip curves that already ran too far in one window
NEAR_HIGH = 0.92       # price now must be at least this share of window high
MIN_RQ_SOL = 1.5       # real SOL reserves at entry, lower bound
MAX_RQ_SOL = 80.0      # real SOL reserves at entry, upper bound
MIN_AGE = 400          # slots since CreateEvent before an entry is allowed

# --- sizing -----------------------------------------------------------------
STAKE_SOL = 1.2        # total SOL into one position
INITIAL_SOL = 0.04     # first buy of a position
ADD_SOL = 0.15         # each pyramid add-on buy
MIN_BUY_SOL = 0.01     # smallest buy worth sending
BUY_SLIP_BPS = 1500    # slippage on buys; sells go out wide open

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.25       # sell when value falls this far below cost
TRAIL = 0.35           # trailing stop, fraction below the position's peak value
TRAIL_ARM = 0.08       # trailing stop arms once value reaches cost * (1 + arm)
FADE_WINDOW = 20       # exit when net SOL over this many slots falls below...
FADE_NET_SOL = -0.5    # ...this (a fade of inflow)
MAX_HOLD = 1200        # exit after this many slots held (unless well up)
HOLD_IF_UP = 1.0       # the time limit does not apply while up at least this much
COOLDOWN = 150         # slots to wait after an exit before re-entering a curve
MAX_ENTRIES = 2        # most entries per curve over the run
MAX_MAIN = 5           # most momentum positions open at once
MAX_EXPOSURE_SOL = 6.0  # most SOL at cost across all positions at once

# --- guardrail pacing -------------------------------------------------------
TARGET_COINS = 25      # round-trip coins to aim for by the end of the window
TARGET_FILLS = 100     # fills to aim for by the end of the window
PACE_SECS = 21600      # the 6-hour window, in seconds of block time
PROBE_SOL = 0.01       # probe round-trip size (the guardrail minimum)
MAX_PROBES = 1         # most probe round trips in flight at once

CURVE_FEE = 0.0125     # protocol + creator fee taken on a trade's proceeds

# --- per-curve tape ---------------------------------------------------------
# trades are (slot, is_buy, sol, user, price); kept only for the lookback.
KEEP_EXTRA = 10


class Tape:
    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.trades = []
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0
        self.invested = invested
        self.exiting = False
        self.filled = False
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}
held = {}
probes = {}            # mint -> True once its probe buy has landed (selling)
my_fills = 0
my_coins = set()       # membership only, never iterated
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def net_flow(t, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    net = 0.0
    for i in range(len(t.trades) - 1, -1, -1):
        slot, is_buy, sol, _user, _price = t.trades[i]
        if slot <= now - window:
            break
        net += sol if is_buy else -sol
    return net


def entry_ok(t, now, rq_sol):
    """True when the tape shows broad, accelerating buy pressure near the high."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.created is None or now - t.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = set()
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers.add(user)
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < net_old:
        return False
    return True


def position_value(state, batch_marks, mint, pos):
    """Current close value of a holding in SOL, curve and tx fees deducted."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    mark = batch_marks.get(mint)
    if mark is not None:
        vq = int(mark["virtual_quote_reserves"])
        vt = int(mark["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = int(pos.token_amount)
    if vt + tokens <= 0:
        return 0.0
    gross = tokens * vq / (vt + tokens) / LAM
    return gross * (1.0 - CURVE_FEE) - state.tx_fee_lamports() / LAM


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    traded = []            # mints with a trade in this batch, in event order
    seen_traded = set()    # membership only
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_fills += 1
            my_coins.add(f["mint"])
    for e in batch["events"]:
        if e.get("block_time") is not None:
            bt = e["block_time"]
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            tape_of(mint).created = e["slot"]
        elif e["event"] == "TradeEvent":
            t = tape_of(mint)
            sol = int(e["sol_amount"]) / LAM
            price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            t.trades.append((e["slot"], e["is_buy"], sol, e["user"], price))
            if mint not in seen_traded:
                seen_traded.add(mint)
                traded.append(mint)
    # Trim tapes to the lookback we still need.
    keep_from = now - max(WINDOW, FADE_WINDOW) - KEEP_EXTRA
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= keep_from:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    cap = state.hello["caps"]["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAM
    orders = []

    # --- exits first --------------------------------------------------------
    for mint, h in list(held.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                held.pop(mint)
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        value = position_value(state, marks, mint, pos)
        cost = int(pos.cost_lamports) / LAM
        if value > h.peak:
            h.peak = value
        h.last_value = value
        exit_now = h.exiting
        if not exit_now and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        if (not exit_now and h.peak >= cost * (1.0 + TRAIL_ARM)
                and value < h.peak * (1.0 - TRAIL)):
            exit_now = True
        if not exit_now and net_flow(tape_of(mint), now, FADE_WINDOW) < FADE_NET_SOL:
            exit_now = True
        if (not exit_now and now - h.opened > MAX_HOLD
                and value < cost * (1.0 + HOLD_IF_UP)):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        sell_pending = any(
            po.order["mint"] == mint and po.order["side"] == "sell"
            for po in state.pending.values()
        )
        if sell_pending:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})

    # --- probe round trips: sell the whole probe once its buy has landed ----
    for mint, selling in list(probes.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                probes.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})
        if not selling:
            probes[mint] = True

    # --- entries and pyramid adds -------------------------------------------
    free = state.free_cash_lamports() / LAM
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested, int(pos.cost_lamports) / LAM if pos is not None else 0.0)
    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = (curve.virtual_quote_reserves / curve.virtual_token_reserves
                 if curve.virtual_token_reserves else 0.0)
        rq_sol = curve.real_quote_reserves / LAM
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
                continue
            if not entry_ok(t, now, rq_sol):
                continue
            want = min(INITIAL_SOL, STAKE_SOL)
        else:
            # Pyramid into strength only: price stepped up from the last add,
            # the position is in profit, and inflow is still positive.
            if h.exiting or not h.filled or h.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_add_price:
                continue
            if h.last_value < int(pos.cost_lamports) / LAM:
                continue
            if net_flow(t, now, WINDOW) <= 0:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD_SOL, STAKE_SOL - h.invested)
        cap_sol = state.max_buy_lamports(mint) / LAM
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx_sol:
            amount = free - tx_sol
        if amount < MIN_BUY_SOL:
            continue
        lamports = int(amount * LAM)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx_sol
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ----
    if (len(probes) < MAX_PROBES and slots_left > 0
            and first_time is not None and last_time is not None):
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < -(-TARGET_COINS * pace // 1)  # ceil
        need_fills = my_fills < -(-TARGET_FILLS * pace // 1)      # ceil
        if need_coins or need_fills:
            min_rq = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if (mint in held or mint in probes or mint in pending_by_mint
                        or mint in state.positions):
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAM < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx_sol:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAM),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx_sol

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
