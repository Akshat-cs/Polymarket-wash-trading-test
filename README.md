# Polymarket wash-trading checker

Detects wash trading on [Polymarket](https://polymarket.com) (Polygon CTF
Exchange) using Bitquery's [`PredictionTrades` API][bq]. Scans the top markets
by USDC volume in a window and runs four wash-trade heuristics per market, then
prints a summary table, per-market top suspect wallets, and a final verdict
panel.

[bq]: https://docs.bitquery.io/docs/examples/polymarket-api/

> **The findings:** see [`ARTICLE.md`](ARTICLE.md) for the full write-up of a
> 96-hour scan over the top-50 Polymarket markets (Apr 25 → Apr 29, 2026).
> Headline number: **$27.28M of estimated wash volume = 12.8% of total reported
> volume**, with one wallet washing 6 of the 8 flagged markets. The raw numbers
> live in [`output/top50_96h.json`](output/top50_96h.json).

---

## What it computes

For each market it extracts the four wash signals defined below, plus a
`Wash %` metric (the share of the market's reported volume that round-tripped
through the same address).

| # | Signal | Trigger | What it catches |
|---|--------|---------|-----------------|
| 1 | `trades / unique wallets` | `> 50` | Bot churn — a real market has many one-shot retail wallets, not a tiny set hammering the book. |
| 2 | `avg trade USD` | `< $5` | Synthetic / dust volume — real fills cluster much higher. |
| 3 | `both-sides %` | `> 70%` | Share of unique wallets that appear as **both** buyer and seller. Real markets sit < 30%. |
| 4 | `median round-trip ratio` | `≥ 0.9` (with ≥3 round-trip wallets) | Per wallet `min(buy_usd, sell_usd) / max(buy_usd, sell_usd)`. Near-1.0 means perfectly balanced flows on the same address — the textbook self-trade. |

A market is **flagged** when ≥2 signals trip (configurable via
`--flag-min-signals`).

> On Polymarket signal **#4 is the decisive one**. Signal #3 is structurally
> inflated by the CTF Exchange's order book (a market maker quoting both sides
> naturally fills as both buyer and seller). Signals #1 and #2 rarely fire
> because Polymarket has enough genuine retail to dilute them at the market
> level. Read `Wash %` first.

---

## Setup

```bash
git clone <this-repo>
cd "Polymarket wash trading"

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# put your Bitquery v2 token into .env (see "Token" below)
```

### Token

You need a Bitquery **v2 access token** (Bearer). Get one at
[account.bitquery.io](https://account.bitquery.io/user/api_v2/access_tokens).
Put it in `.env`:

```bash
BITQUERY_TOKEN=ory_at_...
```

The script targets `https://streaming.bitquery.io/eap` where the prediction
market `realtime` dataset lives (≈4–7 days of rolling history on Polygon).

> **Secrets are gitignored.** `.env` (your real token) is in `.gitignore` and
> will never be committed. `.env.example` is the empty template that ships
> with the repo. **Never put a real token in `.env.example`.** If you ever
> commit one by accident, **rotate it immediately** at
> [account.bitquery.io](https://account.bitquery.io/user/api_v2/access_tokens).

---

## Usage

```bash
# top-50 Polymarket markets in the last 96 hours, dump JSON
.venv/bin/python wash_check.py --hours 96 --top 50 \
    --per-side-wallets 5000 --json-out output/top50_96h.json

# quick recent scan
.venv/bin/python wash_check.py --hours 24 --top 20

# stricter (only flag when 3+ signals trip)
.venv/bin/python wash_check.py --hours 96 --top 50 --flag-min-signals 3

# inspect a single market by Question.Id (the 0x... hash)
.venv/bin/python wash_check.py \
    --question-id 0x4a988370f74fae221e5dfd27ed58707c531647fde9e2292363e1de1628a23f00

.venv/bin/python wash_check.py --help
```

CLI options:

```
--hours              lookback window (default 24, max ~96–168 due to realtime retention)
--top                # of top-volume markets to scan (default 20)
--question-id        Question.Id (0x...) to inspect a single market
--per-side-wallets   per-side wallet cap (default 2000). If hit, title shows '*'.
--min-trades         skip markets with fewer than N trades in the window (default 20)
--flag-min-signals   how many signals trip before a market is flagged (default 2)
--json-out           write the full report to JSON
--endpoint           override the GraphQL endpoint
```

### Optional: smoke-test the Bitquery connection

```bash
.venv/bin/python scripts/sanity_check.py
```

Prints the top 3 markets and a sample of wallet aggregates for the first one,
so you can verify your token + endpoint without running the full scan.

---

## How to read the output

The script prints **three** sections:

### 1. Summary table — one row per market

| Column | What it is | What's bad |
|---|---|---|
| `Volume` | Total USDC traded in window | (context only) |
| `Trades` | Total trade count | (context only) |
| `Wallets` | Unique wallets observed (buyers ∪ sellers) | (context only) |
| `T/W` | trades ÷ wallets — **signal #1** | > 50 |
| `Avg $` | volume ÷ trades — **signal #2** | < $5 |
| `Both%` | % of wallets that are both buyer AND seller — **signal #3** | > 70% (but fires almost everywhere on a CLOB; treat as confirming) |
| `RT≥0.9` | Count of wallets with round-trip ratio ≥ 0.9 (and % of unique wallets) | High absolute number = more wash wallets |
| `MedRT` | Median round-trip ratio across both-sides wallets — **signal #4** | ≥ 0.9 |
| `Wash$` | `2·Σmin(buy,sell)` of round-trip wallets ÷ total volume | **> 30% is loud, > 50% means the market is mostly fake** |
| `Signals` | Which of the 4 signals tripped | More entries = stronger flag |

Flagged rows are red. Rows with one signal tripped are yellow. Clean rows are
default.

### 2. Top suspect wallets per flagged market

For each flagged market, the script prints the top 5 wallets by
`min(buy_usd, sell_usd)` (i.e. the largest closed-loop dollar amount). These
are the actionable addresses to investigate. **Wallets that appear in multiple
markets' suspect lists are the strongest signal of all** — that's a single
operator washing across the venue.

### 3. Final verdict panel

A single Rich-formatted panel at the bottom that says, in plain English:

```
Analyzed N Polymarket markets over the last 96h (~4.0d).
  • Total observed volume:   $X across Y trades
  • Flagged markets (≥2 signals): F of N (% of markets, % of total volume = $Z)
  • Estimated wash volume:   $W = X% of total observed volume
      └ inside flagged markets alone: $V (% of their volume)
  • Distinct wash-suspect wallets surfaced: K
```

The panel is colour-coded:

- **green** → no flagged markets and wash share < 5%
- **yellow** → some wash but contained
- **red** → wash share ≥ 25% **or** ≥ 25% of markets flagged

This is the one number to quote to a stakeholder.

### 4. JSON output

If you pass `--json-out path.json`, the script also writes the full report
including every flagged market, every suspect wallet's per-market buy/sell
totals, trade counts, and round-trip ratios. Useful for downstream notebooks
or for cross-market wallet aggregation.

A simple cross-market wallet pivot from the JSON:

```python
import json, collections
d = json.load(open('output/top50_96h.json'))
suspects = collections.Counter()
for r in d['markets']:
    if not r['flagged']: continue
    for w in r['top_suspects']:
        suspects[w['address']] += 1
for addr, n in suspects.most_common():
    if n >= 2:
        print(f'{addr}  in {n} markets')
```

---

## How it works

Two GraphQL queries against the Bitquery v2 EAP endpoint:

1. **Top markets discovery** — one `PredictionTrades` aggregation grouped by
   `Trade_Prediction_Question_Id`, returning `volume_usd`, `trades`, and
   distinct buyer/seller counts. Powers signals #1 and #2.

2. **Per-market wallet aggregates** — two parallel `PredictionTrades`
   aggregations (`buyers` and `sellers`) using `limitBy` on
   `Trade_OutcomeTrade_Buyer` and `Trade_OutcomeTrade_Seller`, returning
   per-wallet USD and trade count. Merged client-side for signals #3 and #4.

The full GraphQL is in [`wash_check.py`](wash_check.py) (search for
`TOP_MARKETS_QUERY` and `WALLET_AGG_QUERY`).

### Caveats

- `dataset: realtime` retains roughly the **last 4–7 days** for prediction
  markets. For longer history switch to the `archive` dataset (different
  endpoint, slower) or the Kafka stream.
- If a market has more than `--per-side-wallets` distinct buyers or sellers,
  the wallet list is sampled by top USD; the title is suffixed with `*` and
  the signals should be read as a **lower bound** (the real `Wash%` and
  `Both%` are at least what's shown).
- `count(distinct: …)` from the discovery query may not exactly equal the
  `unique_wallets` number we compute client-side (the latter is the union of
  the buyer and seller sets we actually pulled). The detail report uses the
  client-side number.
- Bitquery's `Buyer` / `Seller` fields follow the underlying CTF event
  semantics (see [trade direction docs][bq-trades]). For wash-trade purposes
  what matters is whether the **same address** appears on both sides over
  time, which is exactly what the round-trip ratio captures.

[bq-trades]: https://docs.bitquery.io/docs/examples/prediction-market/prediction-trades-api/#trade-direction

---

## Repo layout

```
Polymarket wash trading/
├── ARTICLE.md                  # the wash-trading write-up
├── README.md                   # this file
├── wash_check.py               # main CLI + analyzer
├── scripts/sanity_check.py     # smoke test for the two queries
├── requirements.txt
├── .env.example                # token template (no secrets)
├── .gitignore                  # ignores .env, output/, .venv/, __pycache__/
└── output/
    └── top50_96h.json          # latest scan output (regenerated each run)
```

---

## License & disclaimer

Use the code freely. The wash-trade attribution in [`ARTICLE.md`](ARTICLE.md)
rests on statistical heuristics applied to public on-chain data, not on
identification of the wallet operators. Read the legal disclaimer at the
bottom of `ARTICLE.md` before redistributing any of the wallet-level findings.
