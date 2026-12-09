"""Launch sniper for the Pump.fun 6H Paper Sprint (paper money only).

Idea: most pump.fun coins die within seconds of launch, and a few run hard.
So buy small stakes in fresh launches that are already hot, take profit at
+20%, and otherwise let the position ride up to a 300-slot hold limit with a
wide stop — losers are cut by the hold limit and by the creator selling, not
by a tight stop (early volatility shakes tight stops out for nothing).

Entry (decided within the first 10 slots after creation, and only on coins
that pass the filter):
- at least 8 trades already seen: the launch is genuinely hot;
- the creator bought at least 0.1 SOL in the create slot (skin in the game)
  and at most 2.5 SOL, and has not sold;
- real SOL reserves between 1 and 30;
- at least 1 non-creator buyer, and other wallets have not sold more than
  they bought;
- net flow over the last 10 slots is not negative.
Stake 0.3 SOL per coin (each reply still capped at 1% of real reserves),
at most 5 positions open. Exits: whole-position sells at +20%, at -50%,
after 300 slots held, or the moment the creator sells while held.

Guardrail pacing: if round-trip coins lag the elapsed share of the 6-hour
window, open tiny 0.01 SOL probe round trips on liquid curves as backup
(the sniper itself normally trades ~90 coins, so this rarely fires).

Parameters were chosen on the dev window with the kit's own simulator
(baselines/pilot/sniper/tools/grid.ts), preferring flat regions over single
best cells: the winning region is broad (TP 15–20%, SL 40–100% all tie,
hold 300–600 all tie, both window halves positive).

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
BPS = 10000

# --- entry window -----------------------------------------------------------
MIN_AGE = 0            # youngest age (slots since create) at which a coin may be bought
MAX_AGE = 10           # oldest age at which a first buy may still be decided
STAKE_SOL = 0.30       # SOL aimed per coin (each reply still capped at 1% of real SOL)
MIN_BUY_SOL = 0.005    # smallest single buy worth paying the tx fee for

# --- hot-launch filter --------------------------------------------------------
MIN_REAL_SOL = 1.0     # real SOL reserves at decision time, lower bound
MAX_REAL_SOL = 30.0    # real SOL reserves at decision time, upper bound
MIN_DEV_BUY_SOL = 0.1  # creator's own buys in the create slot, at least
MAX_DEV_BUY_SOL = 2.5  # creator's own buys in the create slot, at most
MIN_TRADES = 8         # trades seen before entry: the launch must be hot
MIN_BUYERS = 1         # distinct non-creator buyers seen before entry, at least
MIN_FLOW_SOL = 0.0     # net SOL flow over the last FLOW_WINDOW slots, at least
SKIP_DEV_SOLD = True   # creator sold before entry: skip the coin

# --- exits --------------------------------------------------------------------
TP_SOL = 0.20          # sell all once the position is worth this much over cost
SL_SOL = 0.50          # sell all once it is worth this much under cost
TP1_SOL = 10.0         # first take-profit step: sell half once up this much
TP1_PART = 0.5         # share of the position sold at the first take-profit
TRAIL_ARM_SOL = 10.0   # trailing stop arms once value reaches cost * (1 + arm)
TRAIL_SOL = 0.20       # trailing stop: exit on a fall of this much from the peak
MAX_HOLD = 300        # exit after holding this many slots
EXIT_ON_DEV_SELL = True  # exit when the creator sells while held
BUY_SLIP_BPS = 10000   # slippage allowed on buys
SELL_SLIP_BPS = 10000  # sells go out wide open

# --- guardrail pacing ---------------------------------------------------------
TARGET_COINS = 25      # round-trip coins to aim for by the end of the window
PACE_SECS = 21600      # the 6-hour window, in seconds of block time
PROBE_SOL = 0.01       # probe round-trip size (the guardrail minimum)
MAX_PROBES = 1         # most probe round trips in flight at once

CURVE_FEE = 0.0125     # protocol + creator fee taken on a trade's proceeds


class Coin:
    __slots__ = ("create_slot", "creator", "vq0", "vt0", "dev_buy", "trades",
                 "buyers", "bought", "sold_by_others", "big_sell_bps",
                 "dev_sold", "last_trade_slot", "recent", "done", "complete")

    def __init__(self, create_slot, creator, vq0, vt0):
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0.0
        self.trades = 0
        self.buyers = set()
        self.bought = 0.0
        self.sold_by_others = 0.0
        self.big_sell_bps = 0.0
        self.dev_sold = False
        self.last_trade_slot = create_slot
        self.recent = []       # (slot, is_buy, sol) of the last FLOW_WINDOW slots
        self.done = False      # never buy it again (exited, filtered out, completed)
        self.complete = False


class Held:
    __slots__ = ("opened", "best", "dev_sold_at_open", "took_tp1")

    def __init__(self, opened, dev_sold_at_open):
        self.opened = opened
        self.best = 0.0
        self.dev_sold_at_open = dev_sold_at_open
        self.took_tp1 = False


FLOW_WINDOW = 10       # slots of recent tape kept for the flow check

coins = {}
held = {}
probes = {}            # mint -> True once its probe buy has landed (selling)
my_coins = set()       # membership only, never iterated
my_fills = 0
first_time = None
last_time = None


def sell_value(tokens, vq, vt, tx_lamports):
    """What selling `tokens` against (vq, vt) pays after curve fees and tx fee."""
    if tokens <= 0 or vt <= 0:
        return 0.0
    gross = tokens * vq / (vt + tokens) / LAM
    return gross * (1.0 - CURVE_FEE) - tx_lamports / LAM


def recent_flow(c, now):
    """Net SOL (buys minus sells) over the last FLOW_WINDOW slots."""
    net = 0.0
    cut = 0
    for i, (slot, is_buy, sol) in enumerate(c.recent):
        if slot <= now - FLOW_WINDOW:
            cut = i + 1
            continue
        net += sol if is_buy else -sol
    if cut:
        del c.recent[:cut]
    return net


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
            coins[mint] = Coin(e["slot"], e["creator"],
                               int(e["virtual_quote_reserves"]),
                               int(e["virtual_token_reserves"]))
        elif e["event"] == "TradeEvent":
            c = coins.get(mint)
            if c is None:
                continue
            sol = int(e["sol_amount"]) / LAM
            c.trades += 1
            c.last_trade_slot = e["slot"]
            c.recent.append((e["slot"], e["is_buy"], sol))
            is_dev = e["user"] == c.creator
            if e["is_buy"]:
                c.bought += sol
                if is_dev and e["slot"] == c.create_slot:
                    c.dev_buy += sol
                elif not is_dev:
                    c.buyers.add(e["user"])
            elif is_dev:
                c.dev_sold = True
            else:
                c.sold_by_others += sol
                rq_before = int(e["real_quote_reserves"]) / LAM + sol
                if rq_before > 0:
                    bps = sol / rq_before
                    if bps > c.big_sell_bps:
                        c.big_sell_bps = bps
        else:  # CompleteEvent
            c = coins.get(mint)
            if c is not None:
                c.complete = True
                c.done = True
        if e["event"] == "TradeEvent" and mint not in seen_traded:
            seen_traded.add(mint)
            traded.append(mint)

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1
    pending_sell = set()
    pending_buy = set()
    for po in state.pending.values():
        if po.order["side"] == "sell":
            pending_sell.add(po.order["mint"])
        else:
            pending_buy.add(po.order["mint"])

    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- fills: track held positions (harness closes clear them) -------------
    for f in batch["fills"]:
        if f["client_id"].startswith("_"):
            held.pop(f["mint"], None)
            continue
        if f["status"] == "filled" and f["side"] == "buy" and f["mint"] not in held:
            c = coins.get(f["mint"])
            held[f["mint"]] = Held(f["slot"], c.dev_sold if c is not None else False)
    for mint in list(held):
        if mint not in state.positions and mint not in pending_sell and mint not in pending_buy:
            held.pop(mint)

    # --- exits first ----------------------------------------------------------
    for mint, pos in list(state.positions.items()):
        if len(orders) >= cap:
            break
        if mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            # A completed curve is closed by the replay itself; selling it
            # would only come back rejected.
            continue
        h = held.get(mint)
        if h is None:
            c = coins.get(mint)
            h = Held(now, c.dev_sold if c is not None else False)
            held[mint] = h
        mark = marks.get(mint)
        if mark is not None:
            vq = int(mark["virtual_quote_reserves"])
            vt = int(mark["virtual_token_reserves"])
        else:
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
        value = sell_value(int(pos.token_amount), vq, vt, tx)
        cost = int(pos.cost_lamports) / LAM
        if value > h.best:
            h.best = value
        if cost <= 0:
            continue
        c = coins.get(mint)
        exit_now = False
        # First take-profit step: sell half, then let the rest ride the trail.
        if not h.took_tp1 and value >= cost * (1.0 + TP1_SOL):
            part = int(int(pos.token_amount) * TP1_PART)
            if 0 < part < int(pos.token_amount):
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": part,
                               "max_slippage_bps": SELL_SLIP_BPS})
                h.took_tp1 = True
                h.best = 0.0
                if c is not None:
                    c.done = True
                continue
        if value >= cost * (1.0 + TP_SOL):
            exit_now = True
        if value <= cost * (1.0 - SL_SOL):
            exit_now = True
        if (h.best >= cost * (1.0 + TRAIL_ARM_SOL)
                and value <= h.best * (1.0 - TRAIL_SOL)):
            exit_now = True
        if now - h.opened >= MAX_HOLD:
            exit_now = True
        if c is not None and EXIT_ON_DEV_SELL and c.dev_sold and not h.dev_sold_at_open:
            exit_now = True
        if not exit_now:
            continue
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})
        if c is not None:
            c.done = True

    # --- probe round trips: sell the whole probe once its buy has landed ------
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
                       "max_slippage_bps": SELL_SLIP_BPS})
        if not selling:
            probes[mint] = True

    # --- entries ----------------------------------------------------------------
    free = state.free_cash_lamports() / LAM
    tx_sol = tx / LAM
    open_slots = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    for mint in traded:
        if len(orders) >= cap:
            break
        c = coins.get(mint)
        if c is None or c.done or c.complete:
            continue
        age = now - c.create_slot
        if age > MAX_AGE:
            c.done = True
            continue
        if age < MIN_AGE:
            continue
        if open_slots <= 0:
            continue
        if mint in pending_buy or mint in state.positions or mint in probes:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        # Hot-launch filter.
        rq_sol = curve.real_quote_reserves / LAM
        if rq_sol < MIN_REAL_SOL or rq_sol > MAX_REAL_SOL:
            continue
        if c.dev_buy < MIN_DEV_BUY_SOL or c.dev_buy > MAX_DEV_BUY_SOL:
            continue
        if c.trades < MIN_TRADES:
            continue
        if len(c.buyers) < MIN_BUYERS:
            continue
        if SKIP_DEV_SOLD and c.dev_sold:
            c.done = True
            continue
        if c.bought > 0 and c.sold_by_others > c.bought:
            continue
        if recent_flow(c, now) < MIN_FLOW_SOL:
            continue
        amount = min(STAKE_SOL, state.max_buy_lamports(mint) / LAM)
        if amount < MIN_BUY_SOL:
            continue
        if free < amount + tx_sol:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAM),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx_sol
        open_slots -= 1

    # --- guardrail pacing: open a probe when coins lag the pace ----------------
    if (len(probes) < MAX_PROBES and open_slots > 0
            and first_time is not None and last_time is not None):
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < -(-TARGET_COINS * pace // 1)  # ceil
        if need_coins:
            min_rq = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if (mint in held or mint in probes or mint in pending_by_mint
                        or mint in state.positions):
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
