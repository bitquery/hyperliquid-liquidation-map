"""GraphQL queries for the Bitquery Hyperliquid snapshot cubes.

Bitquery takes a snapshot of the whole Hyperliquid exchange about every
12 minutes. Every cube below reads the same snapshot when you pass the same
time in `Block: {Time: {at: $t}}`.
"""

# The newest snapshots: block number and time.
LATEST_SNAPSHOTS = """
{
  Hyperliquid {
    Snapshots(orderBy: {descending: Block_Time}, limit: {count: 3}) {
      Block { Number Time }
    }
  }
}
"""

# Mark price, margin tiers and open interest of one market.
MARKET = """
query Market($t: DateTime!, $coin: String!) {
  Hyperliquid {
    SnapshotMarkets(
      where: {Block: {Time: {at: $t}}, Market: {CoinRaw: {is: $coin}, Protocol: {is: "hypercore"}}}
    ) {
      Block { Number Time }
      Prices { MarkPx OraclePx }
      OpenInterest
      Positions
      Margin { Tiers { LowerBound MaxLeverage MaintenanceDeduction } }
    }
  }
}
"""

# Every open position in one market, 10,000 rows a page.
# Size is signed: negative for a short.
POSITIONS = """
query Positions($t: DateTime!, $coin: String!, $offset: Int!) {
  Hyperliquid {
    SnapshotPositions(
      where: {Block: {Time: {at: $t}}, Market: {CoinRaw: {is: $coin}, Protocol: {is: "hypercore"}}}
      orderBy: {descending: Valuation_PositionValue}
      limit: {count: 10000, offset: $offset}
    ) {
      Block { Number Time }
      Trader { Address }
      IsVault
      Position { Side Size EntryPrice Leverage IsCross }
      Valuation { PositionValue MarkPx }
      Margin { MaintenanceMargin IsolatedRawUsd }
    }
  }
}
"""

# Cross-margin totals of a list of accounts, on every perp dex.
# A cross position is liquidated when the account's cross value falls below
# its cross maintenance margin, so its liquidation price depends on the whole
# account, not on the position alone. Unified accounts (most accounts) share
# that margin across every dex that settles in USDC.
ACCOUNTS = """
query Accounts($t: DateTime!, $addresses: [String!]) {
  Hyperliquid {
    SnapshotAccounts(
      where: {Block: {Time: {at: $t}}, Trader: {Address: {in: $addresses}}}
      limit: {count: 20000}
    ) {
      Block { Number Time }
      Trader { Address }
      Protocol
      Collateral
      Cross { AccountValue MaintenanceMarginUsed }
      Positions
    }
  }
}
"""

# Spot USDC. In a unified account, spot USDC backs the perp positions too.
USDC_BALANCES = """
query Usdc($t: DateTime!, $addresses: [String!]) {
  Hyperliquid {
    SnapshotBalances(
      where: {Block: {Time: {at: $t}}, Token: {is: "USDC"}, Trader: {Address: {in: $addresses}}}
      limit: {count: 20000}
    ) {
      Block { Number Time }
      Trader { Address }
      Total
    }
  }
}
"""

# Waiting stop-loss and take-profit orders. They are not in the public
# order book, so no L2 feed shows them.
TRIGGER_ORDERS = """
query Triggers($t: DateTime!, $coin: String!) {
  Hyperliquid {
    SnapshotOrders(
      where: {Block: {Time: {at: $t}}, Market: {CoinRaw: {is: $coin}, Protocol: {is: "hypercore"}}, IsTrigger: true}
      limit: {count: 50000}
    ) {
      Block { Number Time }
      Trader { Address }
      Side OrderType TriggerPx Size IsPositionTpsl ReduceOnly
    }
  }
}
"""
