#!/usr/bin/env python3
"""Breadth-gated pullback momentum for agent-fun/bars-replay/v1.

Cash is the default. New longs need several assets trending up together
(market breadth), then we buy relative-strength names that have pulled
back a little from their recent high instead of chasing vertical moves.
Exits are a hard stop, a trailing give-back stop once a trade has run,
a trend break, or a time stop. Deterministic, standard library only.
"""
import json
import math
import sys

MAX_POSITIONS = 3
BASE_WEIGHT = 0.20
MIN_WEIGHT = 0.10
MAX_WEIGHT = 0.22
BREADTH_MIN = 0.57
STOP_LOSS = -0.030
TRAIL_ARM = 0.030
TRAIL_GIVEBACK = 0.016
TAKE_PROFIT = 0.050
COOLDOWN_BARS = 5
BUY_SLIPPAGE_BPS = 120
SELL_SLIPPAGE_BPS = 150


def ret(closes, bars):
    if len(closes) <= bars or closes[-1 - bars] <= 0:
        return None
    return closes[-1] / closes[-1 - bars] - 1.0


def ema(closes, span):
    if not closes:
        return None
    k = 2.0 / (span + 1.0)
    value = closes[0]
    for price in closes[1:]:
        value = price * k + value * (1.0 - k)
    return value


def volatility(closes, bars=12):
    if len(closes) < 4:
        return 0.008
    rets = []
    start = max(1, len(closes) - bars)
    for i in range(start, len(closes)):
        if closes[i - 1] > 0:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 3:
        return 0.008
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(0.002, math.sqrt(var))


def median(values):
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.warmup = int(hello.get("warmup_bars", 0))
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scales = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.history = {s: [] for s in self.symbols}
        self.latest = {}
        self.entry_seq = {}
        self.peak_gain = {}
        self.cooldown_until = {}
        self.pending_exit = set()
        self.pending_exit_since = {}
        self.prev_positions = {}
        self.executed = 0
        self.order_count = 0
        self.loss_streak = 0
        self.peak_equity = 0
        self.next_id = 1

    def client_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def value(self, symbol, qty):
        bar = self.latest.get(symbol)
        meta = self.scales.get(symbol)
        if bar is None or meta is None:
            return 0
        price = int(bar["c"])
        return qty * price * 10 ** self.quote_scale // 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"]))

    def features(self, symbol):
        closes = self.history[symbol]
        if len(closes) < 5:
            return None
        r3 = ret(closes, 3)
        r6 = ret(closes, 6) if len(closes) > 6 else r3
        r12 = ret(closes, 12) if len(closes) > 12 else ret(closes, len(closes) - 1)
        r24 = ret(closes, 24) if len(closes) > 24 else r12
        window = closes[-12:]
        pullback = closes[-1] / max(window) - 1.0
        pullback24 = closes[-1] / max(closes[-24:]) - 1.0
        return {
            "close": closes[-1],
            "r3": r3 or 0.0,
            "r6": r6 or 0.0,
            "r12": r12 or 0.0,
            "r24": r24 or 0.0,
            "ema6": ema(closes[-20:], 6),
            "ema12": ema(closes[-30:], 12),
            "ema18": ema(closes[-40:], 18),
            "pullback": pullback,
            "pullback24": pullback24,
            "vol": volatility(closes),
            "n": len(closes),
        }

    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            self.latest[symbol] = bar
            if symbol in self.history:
                self.history[symbol].append(float(bar["c"]))
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {}
        for pos in account["positions"]:
            positions[pos["symbol"]] = (int(pos["qty"]), int(pos["cost_quote_units"]))
        if equity > self.peak_equity:
            self.peak_equity = equity
        # Count fills we can actually see (a symbol appearing is a buy
        # fill, disappearing is a sell fill). The minimum-trades
        # guardrail counts executed trades, so the trade floor below
        # keys off this, not off how many orders we have sent: a
        # rejected or unfilled order must not satisfy the floor.
        for symbol in positions:
            if symbol not in self.prev_positions:
                self.executed += 1
        for symbol in self.prev_positions:
            if symbol not in positions:
                self.executed += 1
        self.prev_positions = dict(positions)
        if seq < self.warmup:
            return []
        elapsed = seq - self.warmup
        force_floor = elapsed >= 58 and self.executed < 8
        feats = {}
        for symbol in self.symbols:
            f = self.features(symbol)
            if f is not None:
                feats[symbol] = f
        orders = []
        # --- exits first: protect capital before looking for new risk ---
        held_after = set(positions)
        for symbol in sorted(positions):
            qty, cost = positions[symbol]
            if qty <= 0 or cost <= 0:
                continue
            if symbol not in self.entry_seq:
                self.entry_seq[symbol] = seq
                self.peak_gain[symbol] = 0.0
            gain = self.value(symbol, qty) / cost - 1.0
            if gain > self.peak_gain.get(symbol, 0.0):
                self.peak_gain[symbol] = gain
            peak = self.peak_gain.get(symbol, 0.0)
            hold = seq - self.entry_seq[symbol]
            f = feats.get(symbol)
            reason = False
            if gain <= STOP_LOSS:
                reason = True
            elif peak >= TRAIL_ARM and gain <= peak - TRAIL_GIVEBACK:
                reason = True
            elif gain >= TAKE_PROFIT:
                reason = True
            elif hold >= 42:
                reason = True
            elif hold >= 30 and gain < 0.002:
                reason = True
            elif f is not None and hold >= 6 and f["r6"] < -0.018 and f["close"] < f["ema12"]:
                reason = True
            elif force_floor and hold >= 1:
                # Late window and still short of the executed-trades
                # floor: close what we hold so the round trip counts,
                # whatever the order tally says.
                reason = True
            # A sell that has not filled by the next batch is resent,
            # not forgotten: the position is still ours and still
            # needs exiting, even if the trigger has since faded.
            retry = (
                symbol in self.pending_exit
                and seq > self.pending_exit_since.get(symbol, seq)
            )
            if reason or retry:
                orders.append({
                    "side": "sell",
                    "client_id": self.client_id(),
                    "symbol": symbol,
                    "qty": str(qty),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                self.order_count += 1
                held_after.discard(symbol)
                if not retry:
                    self.pending_exit.add(symbol)
                    self.pending_exit_since[symbol] = seq
                    self.cooldown_until[symbol] = seq + COOLDOWN_BARS
                    if gain < 0:
                        self.loss_streak += 1
                    else:
                        self.loss_streak = 0
                    self.entry_seq.pop(symbol, None)
                    self.peak_gain.pop(symbol, None)
        for symbol in list(self.pending_exit):
            if symbol not in positions:
                self.pending_exit.discard(symbol)
                self.pending_exit_since.pop(symbol, None)
        # --- breadth gate ---
        if len(feats) < 4 or equity <= 0 or cash <= 0:
            return orders
        up = 0
        turning = 0
        for f in feats.values():
            if f["r6"] > 0 and f["close"] >= f["ema12"]:
                up += 1
            if f["r3"] > 0:
                turning += 1
        breadth = up / len(feats)
        turn_breadth = turning / len(feats)
        med_r3 = median([f["r3"] for f in feats.values()])
        med_r6 = median([f["r6"] for f in feats.values()])
        med_r12 = median([f["r12"] for f in feats.values()])
        # A market-wide air pocket in the last 3 bars is not a pullback to
        # buy: stand aside until it stops falling, however strong a single
        # name looked on the 12-bar window.
        if med_r3 < -0.012 and not force_floor:
            return orders
        # Fallback starts earlier than it used to, but only when the
        # executed-trade pace is actually behind: loosening the gate
        # for a bot that is already trading normally would just add
        # small, low-quality trades. force_floor (elapsed >= 58 and
        # executed < 8) is the hard backstop and ignores the gate.
        fallback = elapsed >= 32 and self.executed <= 3
        strong_fallback = elapsed >= 48 and self.executed < 5
        # The turning branch also needs the 6-bar median to have
        # stopped falling hard: a 3-bar bounce inside a still-falling
        # board is catching knives, not a capitulation rebound.
        gate = (breadth >= BREADTH_MIN and med_r6 > -0.001) or (
            turn_breadth >= 0.71 and med_r3 > 0.001 and med_r6 > -0.008
        )
        if fallback or strong_fallback:
            gate = breadth >= 0.28 or strong_fallback
        if force_floor:
            gate = True
        if not gate:
            return orders
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = 1.0 - equity / self.peak_equity
        if drawdown > 0.07 and not strong_fallback and not force_floor:
            return orders
        size_factor = 1.0
        if self.loss_streak >= 3:
            size_factor *= 0.55
        if drawdown > 0.04:
            size_factor *= 0.6
        if fallback or force_floor:
            # Fallback trades exist to meet the minimum-trades
            # guardrail, not because the setup is good: keep them
            # small so a signal-free window costs little.
            size_factor *= 0.2
        candidates = []
        for symbol, f in feats.items():
            if symbol in held_after or symbol in positions:
                continue
            if seq < self.cooldown_until.get(symbol, -1):
                continue
            rs = f["r12"] - med_r12
            # Three entry shapes, all need the breadth gate above:
            # trend pullback: an established uptrend resting a few
            # percent below its 24-bar high; capitulation rebound: a
            # deep 24-bar drawdown that has started turning up together
            # with the rest of the board; breakout: a strong name
            # pressing its 24-bar high with the EMAs stacked, so a
            # straight-line bull window is not watched from cash.
            # Breakouts only fire when breadth itself is strong (not
            # merely turning) and are capped smaller below, since
            # buying the high pays full fee for the worst location.
            trend_ok = (
                f["r24"] > 0.020
                and f["r12"] > 0.010
                and -0.040 <= f["pullback24"] <= -0.015
                and f["close"] > f["ema18"]
            )
            dip_ok = (
                -0.140 <= f["pullback24"] <= -0.040
                and f["r3"] > 0.003
                and f["r6"] > -0.005
                and f["close"] > f["ema6"] * 0.998
                and f["close"] > f["ema12"] * 0.99
            )
            # The extra filters keep this from chasing vertical
            # spikes: the name must be resting just under its high
            # (not printing it this bar), short-term momentum must be
            # positive but not parabolic, and the whole board must be
            # strong, not just this one name.
            breakout_ok = (
                f["r24"] > 0.030
                and f["r12"] > 0.015
                and 0.0 < f["r6"] < 0.040
                and f["r3"] < 0.015
                and -0.015 < f["pullback24"] < -0.002
                and f["close"] > f["ema12"] > f["ema18"]
                and breadth >= 0.71
                and med_r6 > 0.0
                and med_r12 > 0.010
                and f["vol"] < 0.018
            )
            cap = MAX_WEIGHT
            if force_floor:
                ok = f["r6"] > -0.02
            elif strong_fallback:
                ok = f["r6"] > -0.01
            elif fallback:
                ok = f["r12"] > -0.01 and f["close"] > f["ema18"] * 0.99
            else:
                ok = (
                    (trend_ok or dip_ok or breakout_ok)
                    and f["vol"] < 0.028
                    and f["n"] >= 25
                )
                if breakout_ok and not trend_ok and not dip_ok:
                    cap = 0.15
            if not ok:
                continue
            dip_bonus = min(0.06, max(0.0, -f["pullback24"] - 0.03)) * 0.5
            score = 2.0 * rs + f["r6"] + 0.5 * f["r3"] + dip_bonus
            candidates.append((score, symbol, f, cap))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        slots = MAX_POSITIONS - len(held_after)
        new_buys = 0
        for score, symbol, f, cap in candidates:
            if slots <= 0 or new_buys >= 2:
                break
            # Square-root vol scaling: high-beta names still get a
            # meaningful slice for a rebound, without letting a quiet
            # name dominate just because it barely moves.
            weight = BASE_WEIGHT * math.sqrt(0.008 / f["vol"])
            weight = max(min(0.12, cap), min(cap, weight)) * size_factor
            notional = int(equity * weight)
            notional = min(notional, int(cash * 0.98))
            room = int(equity * 0.235)
            notional = min(notional, room)
            if notional < 1000000:
                continue
            orders.append({
                "side": "buy",
                "client_id": self.client_id(),
                "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.order_count += 1
            cash -= notional
            slots -= 1
            new_buys += 1
            self.entry_seq[symbol] = seq + 1
            self.peak_gain[symbol] = 0.0
        return orders[:16]


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
