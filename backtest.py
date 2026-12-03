"""Test a liquidation map against the liquidations that followed.

Builds the map from the snapshot at --at, reads every liquidation in the
market until --until, and reports how much of the real liquidation volume
came from accounts the map had flagged. Snapshots go back 7 days and
liquidations about 30, so pick a move from the last week.

  python backtest.py --at 2026-12-03T05:14:55Z --until 2026-12-03T06:30:00Z
"""

from __future__ import annotations

import argparse
from collections import defaultdict

import liqmap

LIQUIDATIONS = """
query Liquidations($coin: String!, $since: DateTime!, $till: DateTime!, $offset: Int!) {
  Hyperliquid {
    PerpLiquidations(
      where: {Liquidation: {Market: {CoinRaw: {is: $coin}, Protocol: {is: "hypercore"}}},
              Block: {Time: {since: $since, till: $till}}}
      orderBy: {ascending: Block_Time}
      limit: {count: 10000, offset: $offset}
    ) {
      Block { Time }
      Liquidation {
        Trader { Address }
        LiquidatedUser
        MarkPx
        Execution { Price Size }
        Position { Side }
      }
    }
  }
}
"""


def liquidations(api: liqmap.Api, coin: str, since: str, till: str) -> list[dict]:
    rows, offset = [], 0
    while True:
        page = api.query(LIQUIDATIONS, {"coin": coin, "since": since, "till": till, "offset": offset})["PerpLiquidations"]
        rows += page
        if len(page) < 10000:
            return rows
        offset += 10000


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--coin", default="BTC")
    ap.add_argument("--at", required=True, help="snapshot time (ISO, last 7 days)")
    ap.add_argument("--until", required=True, help="end of the window (ISO)")
    a = ap.parse_args()

    api = liqmap.Api(liqmap.load_token())
    snap = liqmap.fetch(api, a.coin, a.at)
    rows = liqmap.analyse(snap)
    start = snap["block"]["Time"]
    fills = liquidations(api, a.coin, start, a.until)

    # The cube holds both sides of every liquidation fill. Keep the side of the
    # account that was liquidated, or every dollar counts twice.
    own = [f for f in fills if f["Liquidation"]["Trader"]["Address"] == f["Liquidation"]["LiquidatedUser"]]
    print(f"{len(fills):,} liquidation rows, {len(own):,} of them the liquidated account's side")

    for side, worst in (("Long", min), ("Short", max)):
        mine = [f for f in own if f["Liquidation"]["Position"]["Side"] == side]
        if not mine:
            print(f"{side}s: none liquidated")
            continue
        # liquidations trigger on the mark price, so the mark's extreme is the test
        extreme = worst(float(f["Liquidation"]["MarkPx"]) for f in mine)
        lost = defaultdict(float)
        for f in mine:
            lost[f["Liquidation"]["LiquidatedUser"]] += float(f["Liquidation"]["Execution"]["Size"]) * float(f["Liquidation"]["Execution"]["Price"])
        held = {r["address"]: r for r in rows if r["side"] == side}
        flagged = {addr: r for addr, r in held.items()
                   if r["liq_price"] and (r["liq_price"] >= extreme if side == "Long" else r["liq_price"] <= extreme)}
        total = sum(lost.values())
        from_flagged = sum(v for addr, v in lost.items() if addr in flagged)
        not_flagged = sum(v for addr, v in lost.items() if addr in held and addr not in flagged)
        opened_later = sum(v for addr, v in lost.items() if addr not in held)
        hit = [addr for addr in flagged if addr in lost]
        print(f"\n{side}s, mark reached {extreme:,.1f}:")
        print(f"  map flagged {len(flagged):,} accounts holding {liqmap.usd(sum(r['value'] for r in flagged.values()))};"
              f" {len(hit):,} of them were liquidated")
        print(f"  liquidated: {liqmap.usd(total)} from {len(lost):,} accounts")
        print(f"    {from_flagged / total:6.1%} from accounts the map flagged")
        print(f"    {not_flagged / total:6.1%} from accounts it held but did not flag")
        print(f"    {opened_later / total:6.1%} from positions opened after the snapshot")
