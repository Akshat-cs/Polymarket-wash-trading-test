# How Much of Polymarket's Volume Is Wash Trading? We Measured It.

_Polymarket • Wash Trading • Prediction Markets • On-chain Analysis • April 29, 2026_

We pulled four days of Polymarket trades from Bitquery's prediction-market API on Polygon (April 25 to April 29, 2026), scanned the top 50 markets by USDC volume, and applied four wash-trade signals to each one. **8 of the 50 markets tripped at least 2 of the 4 signals. Across all 50 markets, $27.28M (12.8% of $212.74M of reported volume) is round-trip dollars cycled through the same wallets. Inside the 8 flagged markets, that share rises to 53% of their reported volume.**

This article explains the four signals, how we applied them with two GraphQL queries, and what each flagged market looks like.

## The four signals

**Signal 1 — Trades per unique wallet > 50.** Catches bot churn. A real market has many one-shot retail wallets, not a tiny set hammering the book.

**Signal 2 — Average trade size in USD < $5.** Catches synthetic dust fills. Real bettors transact in larger sizes.

**Signal 3 — Share of wallets that appear as both buyer and seller > 70%.** Catches self-trading. The same address shows up on both sides of the market.

**Signal 4 — Per-wallet round-trip ratio ≥ 0.9.** Defined as `min(buy_usd, sell_usd) / max(buy_usd, sell_usd)`. We use the median across wallets that appeared as both buyer and seller (with at least 3 such wallets). Catches closed-loop dollars — a wallet bought and sold the same outcome in nearly equal amounts.

A market is **flagged** when at least 2 signals trip.

On Polymarket, signal 4 is the decisive one. Signal 3 is structurally inflated by the CTF Exchange order book — a market maker quoting both sides will naturally fill as both buyer and seller. Signals 1 and 2 rarely fire because Polymarket has enough genuine retail to dilute them at the market level. The "wash share" we report below is the dollar version of signal 4: the share of a market's reported volume that came from wallets with round-trip ratio ≥ 0.9.

## How we applied them

Two GraphQL queries against Bitquery's `PredictionTrades` API on `network: matic`, `dataset: realtime` (≈4–7 day rolling window):

**Query 1 — top markets discovery.** One aggregation grouped by `Trade_Prediction_Question_Id` returning per-market `volume_usd`, trade count, distinct buyers, distinct sellers. Powers signals 1 and 2.

**Query 2 — per-market wallet aggregates.** Two parallel aggregations grouped by `Trade_OutcomeTrade_Buyer` and `Trade_OutcomeTrade_Seller` returning per-wallet `buy_usd`, `sell_usd`, and trade count. Merged client-side by address — every address that appears on both sides becomes one row with both totals. Powers signals 3 and 4.

Polymarket-only is enforced via `Trade.Prediction.Marketplace.ProtocolName = "polymarket"`.

## Results — the 8 flagged markets

Numbers below are read as: **Wash share** is the share of reported volume that came from wallets with round-trip ratio ≥ 0.9 (each round-trip leg counted once). **Median round-trip ratio (MedRT)** is the median of `min(buy,sell)/max(buy,sell)` across both-sides wallets. **Both-sides %** is the share of unique wallets that appeared as both buyer and seller.

**Will Club Atlético de Madrid win on 2026-04-25?** — $2.38M volume, 8,013 trades, 1,483 wallets. Both-sides 88%. MedRT 0.93. Wash share **83%**.

**Sabres vs. Bruins (NHL)** — $1.57M volume, 6,241 trades, 1,307 wallets. Both-sides 89%. MedRT 0.92. Wash share **75%**.

**Spread: Pistons (-3.5) (NBA)** — $1.92M volume, 5,952 trades, 982 wallets. Both-sides 89%. MedRT 0.96. Wash share **74%**.

**Spread: Nuggets (-11.5) (NBA)** — $2.98M volume, 10,045 trades, 1,693 wallets. Both-sides 90%. MedRT 0.96. Wash share **69%**.

**Spread: Celtics (-7.5) (NBA)** — $1.50M volume, 4,481 trades, 820 wallets. Both-sides 86%. MedRT 0.92. Wash share **57%**.

**Will Manchester United FC win on 2026-04-27?** — $3.01M volume, 18,814 trades, 3,453 wallets. Both-sides 92%. MedRT 0.96. Wash share **54%**.

**Trump out as President by April 30?** — $2.64M volume, 3,682 trades, 957 wallets. Both-sides 87%. MedRT 1.00. Wash share 18%.

**Will the Fed decrease interest rates by 50+ bps after the April 2026 meeting?** — $2.06M volume, 1,010 trades, 388 wallets. Both-sides 97%. MedRT 1.00. Wash share <1%.

The two markets at the bottom (Trump, Fed) trip on MedRT = 1.00 rather than on the dollar wash share — many wallets there have _exactly equal_ buy and sell amounts measured to the cent (for example $300.13 / $300.13, $200.06 / $200.06), but the dollar size is small relative to total market volume.

## What round-trip ratio ≥ 0.9 looks like in practice

The single largest both-sides wallet on the Atlético Madrid market, `0x2eb10cb8596bf8c8ef409f72cfb5eb6438054ea4`, shows the pattern clearly. It bought $750,900 worth of the "Atlético Madrid wins" outcome and sold $772,414 worth of the same outcome over 404 trades in four days. Round-trip ratio: 0.972. Net cash position over the window: −$21,514.

A wallet that buys and sells the same outcome in nearly equal dollar amounts over the same window has effectively zero net position on the question. The volume it contributes to the market's reported total is by definition not directional bets — it is the same dollars cycling in and out. That is what signal 4 measures, and that is why we double the smaller leg when reporting the market-level wash share (one wash round-trip is a buy plus a sell, both of which counted toward reported volume).

The Atlético wallet alone was party to 64% of the trades on that market (32% of buy-side volume and 32% of sell-side volume). Combined with the other 705 wallets that crossed the round-trip-ratio threshold there, the market's $1.97M of two-sided round-trip activity is **82.6% of its reported $2.38M volume**.

## Final verdict

- 50 Polymarket markets analyzed over 96 hours
- $212.74M of reported USDC volume across 648,871 trades
- 8 markets flagged (16% of markets, 8.5% of total volume = $18.07M)
- **Estimated wash volume: $27.28M = 12.8% of total reported volume**
- Inside the 8 flagged markets alone, **53% of reported volume is round-trip**
- 62 distinct wallets crossed the round-trip-ratio ≥ 0.9 threshold inside the flagged markets

About one in every eight dollars of reported volume on Polymarket's top-50 markets in the last four days came from wallets that bought and sold the same outcome in roughly equal amounts.

These are statistical signals, not motive determinations. A wallet that round-trips the same outcome at the same dollar size is mechanically producing closed-loop volume regardless of intent — but the on-chain data does not tell us whether the operator is washing for incentives, market-making badly, or running an unrelated automated strategy that happens to balance out. The numbers are reproducible; the interpretation is the reader's.

## Resources

**Code, queries, and raw output:** `https://github.com/Akshat-cs/Polymarket-wash-trading-test`

Reproduce with:

```bash
.venv/bin/python wash_check.py --hours 96 --top 50 --per-side-wallets 5000 \
    --json-out output/top50_96h.json
```

Expected: ~8 flagged markets, ~12–13% wash share of total observed volume. Numbers will drift slightly run-to-run as the realtime window slides forward.

- Bitquery GraphQL IDE: ide.bitquery.io
- Polymarket API docs: docs.bitquery.io/docs/examples/polymarket-api/
- Prediction Trades API: docs.bitquery.io/docs/examples/prediction-market/prediction-trades-api/

The full per-wallet buy/sell totals, trade counts, and round-trip ratios for every flagged market are in `output/top50_96h.json` in the repository.

---

### Legal disclaimer

This article is based entirely on public on-chain data from the Polygon blockchain, indexed by Bitquery. The wash-trading attribution rests on statistical heuristics — round-trip ratios, both-sides participation, trades per wallet, and average trade size — applied to public transaction data. It does not rest on access to the wallet operators' off-chain identities or intent. The wallet address named here is a public on-chain identifier, not an identified person. We are not asserting that the named wallet or its controller has committed any crime under any specific jurisdiction. Wash-trading legality varies by jurisdiction and by the specific facts of each case. A wallet's round-trip behaviour is a mechanical observation about its on-chain trades, not a determination of motive. Nothing in this article is legal advice, financial advice, or investment advice. Readers can reproduce the analysis independently using the queries and runner script in the linked repository. If you control a named wallet or market and believe the analysis is mistaken, please reach out with the relevant evidence and we will publish a correction.
