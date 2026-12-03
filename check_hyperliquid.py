"""Check our liquidation prices against Hyperliquid's own.

Builds the map from the newest Bitquery snapshot, then asks Hyperliquid's
public info API (clearinghouseState) for the same accounts and compares its
liquidationPx with ours. Only positions that did not change between the
snapshot and the check (same size, same entry price) are compared.

  python check_hyperliquid.py               # 50 largest near the line + 150 at random
  python check_hyperliquid.py --sample 400 --log data/check.csv
"""

from __future__ import annotations

import argparse
import csv
import random
import time

import requests

import liqmap

INFO = "https://api.hyperliquid.xyz/info"


def hyperliquid_state(address: str) -> dict:
    for attempt in range(4):
        try:
            return requests.post(INFO, json={"type": "clearinghouseState", "user": address}, timeout=30).json()
        except (requests.RequestException, ValueError):
            time.sleep(2 ** attempt)
    return {}


def account_mode(address: str) -> str:
    try:
        return requests.post(INFO, json={"type": "userAbstraction", "user": address}, timeout=30).json()
    except (requests.RequestException, ValueError):
        return ""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--coin", default="BTC")
    ap.add_argument("--sample", type=int, default=150, help="random positions to check (default 150)")
    ap.add_argument("--largest", type=int, default=50, help="largest positions within 10%% of the line (default 50)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--log", help="CSV file for every comparison")
    a = ap.parse_args()

    api = liqmap.Api(liqmap.load_token())
    snap = liqmap.fetch(api, a.coin, None)
    rows = liqmap.analyse(snap)
    print(f"snapshot {snap['block']['Time']}, {len(rows):,} positions; asking Hyperliquid...")
    near = sorted((r for r in rows if r["distance"] is not None and abs(r["distance"]) <= 0.10),
                  key=lambda r: -r["value"])
    random.seed(a.seed)
    picked, seen = [], set()
    for r in near[:a.largest] + random.sample(rows, a.sample):
        if r["address"] not in seen:
            seen.add(r["address"])
            picked.append(r)

    out = []
    for r in picked:
        state = hyperliquid_state(r["address"])
        hl = [p["position"] for p in state.get("assetPositions", []) if p["position"]["coin"] == a.coin]
        row = {"address": r["address"], "side": r["side"], "cross": r["cross"],
               "other_cross_positions": r["other_cross_positions"], "value": round(r["value"], 2),
               "ours": round(r["liq_price"], 2), "hyperliquid": "", "status": "", "gap": "",
               "mode": account_mode(r["address"]) if r["cross"] else "isolated"}
        if not hl:
            row["status"] = "closed since the snapshot"
        elif abs(float(hl[0]["szi"]) - r["size"]) > 1e-9 or abs(float(hl[0]["entryPx"]) - r["entry"]) > 1e-6:
            row["status"] = "changed since the snapshot"
        else:
            theirs = float(hl[0]["liquidationPx"] or 0)
            row["hyperliquid"] = round(theirs, 2)
            row["status"] = "compared"
            row["gap"] = abs(r["liq_price"] - theirs) / theirs if theirs else (0.0 if not r["liq_price"] else 1.0)
        out.append(row)
        time.sleep(0.2)  # stay well inside Hyperliquid's rate limit

    done = [o for o in out if o["status"] == "compared"]
    print(f"{len(out)} positions asked, {len(done)} unchanged and compared")
    for label, group in (("all", done), ("isolated", [o for o in done if not o["cross"]]),
                         ("cross, BTC only", [o for o in done if o["cross"] and o["other_cross_positions"] == 0]),
                         ("cross, more positions", [o for o in done if o["cross"] and o["other_cross_positions"] > 0])):
        if group:
            close = sum(1 for o in group if o["gap"] <= 0.001)
            near1 = sum(1 for o in group if o["gap"] <= 0.01)
            print(f"  {label:<22} {len(group):>4}   within 0.1%: {close:>4}   within 1%: {near1:>4}")
    if a.log:
        with open(a.log, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(out[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(out)
        print("wrote", a.log)
