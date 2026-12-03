# Hyperliquid liquidation map

Every open BTC position on Hyperliquid, its liquidation price, and the stop
orders near it, from one Bitquery snapshot of the whole exchange. Prints a
price ladder: the dollar value that liquidates at each 1% step, and the
stop-losses waiting at the same prices.

```
BTC liquidation map  ·  snapshot 2026-12-03 05:14:54 UTC  ·  mark $58,611

    price   move  liquidated at this step                          stops
   60,955    +4%  shorts ██                                    $4.9M    $10.0M
   60,369    +3%  shorts █████                                $14.8M    $58.9M
   59,783    +2%  shorts ██████                               $16.8M     $6.1M
   59,197    +1%  shorts                                         $6k     $2.4M
   58,611   mark  ──────────────────────────────────────────────────────
   58,025    -1%  longs  ████████                             $23.1M    $11.3M
   57,439    -2%  longs  ███████████████████                  $55.6M    $20.7M
   56,853    -3%  longs  ██████████                           $29.6M    $10.2M
   56,267    -4%  longs  █████████                            $26.0M     $3.5M

Within a 5% move: $145.3M of longs below, $46.7M of shorts above, 5,386 positions.
```

Walkthrough: [Hyperliquid API: build a BTC liquidation map](https://bitquery.io/blog/hyperliquid-liquidation-map)

On 3 December 2026 this map, built from the 05:14 UTC snapshot, flagged the
accounts that produced 90.4% of the $83.0M of BTC longs liquidated as the
price fell 4.2% over the next hour (`backtest.py`).

## Run it

```bash
git clone https://github.com/bitquery/hyperliquid-liquidation-map && cd hyperliquid-liquidation-map
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
echo 'BITQUERY_TOKEN=your_access_token' > .env
python liqmap.py
```

Get a token at [account.bitquery.io](https://account.bitquery.io/auth/signup).

| Command | What it does |
|---|---|
| `python liqmap.py` | BTC map from the newest snapshot, ±10% in 1% steps |
| `python liqmap.py --coin ETH --range 15 --step 0.5` | Any market, any range and step |
| `python liqmap.py --at 2026-12-03T05:14:55Z --out data/` | The map at a past snapshot (last 7 days), with `positions.csv` and `ladder.csv` |
| `python liqmap.py --standard` | Count only the main exchange's cross account as collateral |
| `python check_hyperliquid.py` | Compare our liquidation prices with Hyperliquid's own `liquidationPx` |
| `python backtest.py --at ... --until ...` | How much of a real liquidation wave the map flagged in advance |

## How a liquidation price is worked out

Bitquery's `SnapshotPositions` gives each position's size, mark price and
maintenance margin, but not its liquidation price. `liqmap.py` solves for the
price `p` where the margin left equals the maintenance margin:

```
collateral + size × p  =  other positions' maintenance margin + rate × |size| × p − deduction
```

- **Isolated**: collateral is the position's `Margin.IsolatedRawUsd`.
- **Cross**: collateral is the account's cross value with this position taken
  out. Hyperliquid's default unified account shares margin across every dex
  that settles in USDC and counts spot USDC too, so `liqmap.py` adds the
  account's `SnapshotAccounts` rows on every USDC dex and its spot USDC from
  `SnapshotBalances`. The other positions are held at their snapshot prices.
- `rate` is half the initial margin at max leverage (1.25% for BTC), and the
  margin tier that applies at the liquidation price is used.

## Five things the code handles

1. **No liquidation price in the data.** It is computed, as above, and
   `check_hyperliquid.py` checks it against Hyperliquid's own.
2. **Spot USDC backs unified accounts.** Leave it out and big cross longs look
   much closer to liquidation than they are.
3. **A position stop-loss has size 0.** It closes the whole position, so the
   size comes from the owner's position.
4. **Liquidation rows hold both sides of every fill.** `backtest.py` keeps the
   liquidated account's side, or every dollar counts twice.
5. **Cubes finish a new snapshot at different times.** With no `--at`,
   `liqmap.py` takes the newest snapshot that every cube has finished, and
   asserts that all rows share one block.

## Cost

A BTC map is 28 GraphQL queries. Snapshots are query-only, so no stream is
needed, and Hyperliquid data is on every self-service plan from $49 a month.
Queries are billed in points by the data they read: ask only for the fields
you need, and filter `SnapshotOrders` by `TriggerPx` to read fewer orders.

## Files

- `queries.py`: the GraphQL queries
- `liqmap.py`: fetch, liquidation prices, ladder, CSV output
- `check_hyperliquid.py`: comparison with Hyperliquid's info API
- `backtest.py`: the map against the liquidations that followed

This repository reads data only. It places no orders and holds no keys.

MIT licence.
