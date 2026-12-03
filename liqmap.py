"""Hyperliquid liquidation map: every open position, its liquidation price,
and the stop orders near it, from one Bitquery snapshot.

  python liqmap.py                      # BTC, latest snapshot, +-10% in 1% steps
  python liqmap.py --coin ETH --range 15
  python liqmap.py --at 2026-12-03T07:00:30Z --out data/

The token comes from BITQUERY_TOKEN or a .env file next to this script.
Runs on Python 3.9 or newer.
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests

from queries import ACCOUNTS, LATEST_SNAPSHOTS, MARKET, POSITIONS, TRIGGER_ORDERS, USDC_BALANCES

URL = "https://streaming.bitquery.io/graphql"
BATCH = 2000  # addresses per accounts query


def load_token() -> str:
    token = os.environ.get("BITQUERY_TOKEN")
    env = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not token and os.path.exists(env):
        for line in open(env):
            if line.startswith("BITQUERY_TOKEN="):
                token = line.split("=", 1)[1].strip()
    if not token:
        sys.exit("Set BITQUERY_TOKEN, or put BITQUERY_TOKEN=... in .env")
    return token


class Api:
    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.calls = 0

    def query(self, q: str, variables: dict | None = None) -> dict:
        for attempt in range(4):
            try:
                r = self.session.post(URL, json={"query": q, "variables": variables or {}}, timeout=300)
                body = r.json()
            except (requests.RequestException, ValueError):
                time.sleep(2 ** attempt)
                continue
            self.calls += 1
            if body.get("errors"):  # GraphQL errors arrive with HTTP 200
                sys.exit("query failed: " + body["errors"][0]["message"])
            return body["data"]["Hyperliquid"]
        sys.exit("query failed after 4 tries")


# ---- fetch one snapshot ------------------------------------------------------

def at_second(block_time: str) -> str:
    """The snapshot's time rounded up to the next second. The `at` filter
    reads the latest snapshot at or before the time it gets, and it compares
    whole seconds, so the exact block time would select the snapshot before."""
    t = datetime.fromisoformat(block_time.replace("Z", "+00:00"))
    return (t.replace(microsecond=0) + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_at(api: Api, coin: str, at: str) -> dict:
    """Every position, cross account, USDC balance and trigger order of one
    market, all from the snapshot at or before `at`."""
    v = {"t": at, "coin": coin}
    market = api.query(MARKET, v)["SnapshotMarkets"]
    if not market:
        sys.exit(f"no market {coin} in the snapshot at {at}")
    positions, offset = [], 0
    while True:
        page = api.query(POSITIONS, {**v, "offset": offset})["SnapshotPositions"]
        positions += page
        if len(page) < 10000:
            break
        offset += 10000
    cross = sorted({p["Trader"]["Address"] for p in positions if p["Position"]["IsCross"]})
    accounts, usdc = [], []
    for i in range(0, len(cross), BATCH):
        batch = {"t": at, "addresses": cross[i:i + BATCH]}
        accounts += api.query(ACCOUNTS, batch)["SnapshotAccounts"]
        usdc += api.query(USDC_BALANCES, batch)["SnapshotBalances"]
    triggers = api.query(TRIGGER_ORDERS, v)["SnapshotOrders"]
    blocks = {r["Block"]["Number"] for r in market + positions + accounts + usdc + triggers}
    return {"block": market[0]["Block"], "blocks": blocks, "market": market[0], "positions": positions,
            "accounts": accounts, "usdc": usdc, "triggers": triggers}


def fetch(api: Api, coin: str, at: str | None) -> dict:
    """With no time given, take the newest snapshot that every cube has
    finished writing: a new snapshot can show up in one cube minutes before
    another."""
    if at:
        snap = fetch_at(api, coin, at)
    else:
        for s in api.query(LATEST_SNAPSHOTS)["Snapshots"]:
            snap = fetch_at(api, coin, at_second(s["Block"]["Time"]))
            if len(snap["blocks"]) == 1:
                break
            print(f"-- snapshot {s['Block']['Time']} is still being written, using the one before",
                  file=sys.stderr)
    assert len(snap["blocks"]) == 1, f"rows from more than one snapshot: {snap['blocks']}"
    return snap


# ---- liquidation prices ------------------------------------------------------

def margin_tiers(market: dict) -> list[tuple[float, float, float]]:
    """(lower bound in USD, maintenance margin rate, deduction) per tier.
    Maintenance margin is half the initial margin at max leverage."""
    t = market["Margin"]["Tiers"]
    return sorted((float(lb), 1 / (2 * ml), float(d))
                  for lb, ml, d in zip(t["LowerBound"], t["MaxLeverage"], t["MaintenanceDeduction"]))


def liquidation_price(size: float, a: float, b: float, tiers) -> float:
    """Price p at which  a + size*p  =  b + rate*|size|*p - deduction.

    The left side is the margin's value at price p, the right side the
    maintenance margin it must cover. For an isolated position a is its raw
    USD and b is 0. For a cross position a is the account value minus the
    position's value now, and b is the maintenance margin of the account's
    other positions, held where they are. Returns 0 when the position cannot
    be liquidated at any positive price.
    """
    p = 0.0
    for i, (lower, rate, deduction) in enumerate(tiers):
        upper = tiers[i + 1][0] if i + 1 < len(tiers) else math.inf
        p = (b - deduction - a) / (size - rate * abs(size))
        if p <= 0:
            return 0.0
        if lower <= abs(size) * p < upper:  # the tier that applies at that price
            return p
    return p


def analyse(snap: dict, standard: bool = False) -> list[dict]:
    """One row per position, with its liquidation price.

    Cross collateral follows the unified account, Hyperliquid's most common
    mode: the cross value and maintenance margin of every dex that settles in
    USDC, plus spot USDC. With standard=True, only the main exchange's cross
    account counts, as for a standard account.
    """
    tiers = margin_tiers(snap["market"])
    value, maint, others = defaultdict(float), defaultdict(float), defaultdict(int)
    for acc in snap["accounts"]:
        if acc["Collateral"] != "USDC" or (standard and acc["Protocol"] != "hypercore"):
            continue
        addr = acc["Trader"]["Address"]
        value[addr] += float(acc["Cross"]["AccountValue"])
        maint[addr] += float(acc["Cross"]["MaintenanceMarginUsed"])
        others[addr] += acc["Positions"]
    if not standard:
        for bal in snap["usdc"]:
            value[bal["Trader"]["Address"]] += float(bal["Total"])
    rows = []
    for p in snap["positions"]:
        addr = p["Trader"]["Address"]
        size = float(p["Position"]["Size"])
        mark = float(p["Valuation"]["MarkPx"])
        own_mm = float(p["Margin"]["MaintenanceMargin"])
        if p["Position"]["IsCross"]:
            a = value[addr] - size * mark   # collateral with this position taken out
            b = maint[addr] - own_mm        # what the other positions must keep
            n_other = others[addr] - 1
        else:
            a, b, n_other = float(p["Margin"]["IsolatedRawUsd"]), 0.0, 0
        liq = liquidation_price(size, a, b, tiers)
        rows.append({
            "address": addr, "vault": p["IsVault"],
            "side": p["Position"]["Side"], "cross": p["Position"]["IsCross"],
            "leverage": p["Position"]["Leverage"], "size": size,
            "entry": float(p["Position"]["EntryPrice"]), "mark": mark,
            "value": float(p["Valuation"]["PositionValue"]),
            "liq_price": liq, "distance": liq / mark - 1 if liq else None,
            "other_cross_positions": n_other,
        })
    return rows


# ---- the ladder --------------------------------------------------------------

def step_of(price: float, mark: float, step: float) -> int:
    """Signed step number: +1 is the first step above the mark, -1 the first below."""
    move = (price / mark - 1) * 100 / step
    return math.floor(move) + 1 if move >= 0 else -(math.floor(-move) + 1)


def ladder(rows: list[dict], triggers: list[dict], mark: float, rng: int, step: float) -> list[dict]:
    liq_usd, liq_n, stop_usd = defaultdict(float), defaultdict(int), defaultdict(float)
    for r in rows:
        if not r["liq_price"]:
            continue
        k = step_of(r["liq_price"], mark, step)
        # longs are liquidated on the way down, shorts on the way up
        if (r["side"] == "Long") == (k < 0):
            liq_usd[k] += r["value"]
            liq_n[k] += 1
    sizes = {r["address"]: abs(r["size"]) for r in rows}
    for o in triggers:
        if "Stop" not in o["OrderType"]:
            continue  # take-profits close in profit; the map shows stop-losses
        size = float(o["Size"])
        if size == 0 and o["IsPositionTpsl"]:
            # a position TP/SL closes the whole position, so its Size is 0
            size = sizes.get(o["Trader"]["Address"], 0.0)
        price = float(o["TriggerPx"])
        k = step_of(price, mark, step)
        if (o["Side"] == "Sell") == (k < 0):
            stop_usd[k] += size * price
    steps = int(rng / step)
    return [{"step": k, "move_pct": k * step, "price": mark * (1 + k * step / 100),
             "liquidations_usd": liq_usd[k], "positions": liq_n[k], "stops_usd": stop_usd[k]}
            for k in list(range(steps, 0, -1)) + list(range(-1, -steps - 1, -1))]


# ---- output ------------------------------------------------------------------

def usd(v: float) -> str:
    return f"${v / 1e6:,.1f}M" if v >= 1e5 else f"${v / 1e3:,.0f}k"


def print_ladder(coin: str, snap: dict, mark: float, table: list[dict], rows: list[dict], window: int):
    width = 34
    top = max(t["liquidations_usd"] for t in table) or 1
    print(f"\n{coin} liquidation map  ·  snapshot {snap['block']['Time'][:19].replace('T', ' ')} UTC"
          f"  ·  mark ${mark:,.0f}\n")
    print(f"{'price':>9} {'move':>6}  {'liquidated at this step':<{width + 10}} {'stops':>9}")
    for t in table:
        if t["step"] == -1:
            print(f"{mark:>9,.0f} {'mark':>6}  " + "─" * (width + 20))
        bar = "█" * round(t["liquidations_usd"] / top * width)
        side = "shorts" if t["step"] > 0 else "longs "
        print(f"{t['price']:>9,.0f} {t['move_pct']:>+5.0f}%  {side} {bar:<{width}} "
              f"{usd(t['liquidations_usd']):>8}  {usd(t['stops_usd']):>8}")
    near = [r for r in rows if r["distance"] is not None and abs(r["distance"]) <= window / 100
            and (r["side"] == "Long") == (r["distance"] < 0)]
    longs = sum(r["value"] for r in near if r["side"] == "Long")
    shorts = sum(r["value"] for r in near if r["side"] == "Short")
    print(f"\nWithin a {window}% move: {usd(longs)} of longs below, {usd(shorts)} of shorts above, "
          f"{len(near):,} positions.")
    print("Values are position value at the snapshot's mark price. Stops are stop-loss trigger orders.")


def write_csv(path: str, rows: list[dict]):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--coin", default="BTC")
    ap.add_argument("--at", help="snapshot time (ISO, last 7 days); default: the latest snapshot")
    ap.add_argument("--range", type=int, default=10, help="percent above and below the mark (default 10)")
    ap.add_argument("--step", type=float, default=1.0, help="step size in percent (default 1)")
    ap.add_argument("--window", type=int, default=5, help="the move to total up (default 5%%)")
    ap.add_argument("--standard", action="store_true",
                    help="count only the main exchange's cross account as collateral (standard accounts)")
    ap.add_argument("--out", help="folder for positions.csv and ladder.csv")
    a = ap.parse_args()

    api = Api(load_token())
    snap = fetch(api, a.coin, a.at)
    mark = float(snap["market"]["Prices"]["MarkPx"])
    rows = analyse(snap, a.standard)
    table = ladder(rows, snap["triggers"], mark, a.range, a.step)
    print_ladder(a.coin, snap, mark, table, rows, a.window)
    print(f"{len(rows):,} positions, {len(snap['accounts']):,} cross accounts, "
          f"{len(snap['triggers']):,} trigger orders, {api.calls} API calls.")
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        stamp = snap["block"]["Time"][:16].replace(":", "").replace("-", "")
        write_csv(os.path.join(a.out, f"{a.coin}_{stamp}_positions.csv"), rows)
        write_csv(os.path.join(a.out, f"{a.coin}_{stamp}_ladder.csv"), table)
        print(f"wrote {a.out}/{a.coin}_{stamp}_*.csv")
