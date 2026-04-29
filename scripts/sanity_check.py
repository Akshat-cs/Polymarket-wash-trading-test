"""Tiny smoke test: run the two queries against Bitquery and print the raw shape."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from wash_check import (  # noqa: E402
    TOP_MARKETS_QUERY,
    WALLET_AGG_QUERY,
    BitqueryClient,
)


def _iso_since(hours: float) -> str:
    epoch = time.time() - hours * 3600
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def main() -> int:
    load_dotenv(ROOT / ".env")
    token = os.environ.get("BITQUERY_TOKEN", "").strip()
    endpoint = os.environ.get("BITQUERY_ENDPOINT", "").strip() or "https://streaming.bitquery.io/eap"
    print(f"endpoint: {endpoint}")
    print(f"token present: {bool(token)} (len={len(token)})")

    client = BitqueryClient(token=token, endpoint=endpoint)
    since = _iso_since(96)
    print(f"since: {since}\n")

    print("== TOP_MARKETS_QUERY (limit 3) ==")
    data = client.query(TOP_MARKETS_QUERY, {"since": since, "limit": 3})
    rows = (data.get("EVM") or {}).get("PredictionTrades") or []
    for r in rows:
        q = r["Trade"]["Prediction"]["Question"]
        print(
            f"  {q.get('MarketId'):>10}  vol=${float(r['volume_usd'] or 0):>14,.0f}  "
            f"trades={int(r['trades'] or 0):>7}  buyers={int(r['buyers'] or 0):>5}  "
            f"sellers={int(r['sellers'] or 0):>5}  | {(q.get('Title') or '')[:70]}"
        )
    if not rows:
        print("  (empty result)")
        return 1

    qid = rows[0]["Trade"]["Prediction"]["Question"]["Id"]
    print(f"\n== WALLET_AGG_QUERY for Question.Id={qid} (perSide=10) ==")
    data2 = client.query(
        WALLET_AGG_QUERY, {"questionId": qid, "since": since, "perSide": 10}
    )
    evm = data2.get("EVM") or {}
    print(f"  buyers returned: {len(evm.get('buyers') or [])}")
    print(f"  sellers returned: {len(evm.get('sellers') or [])}")
    print("  sample buyer rows:")
    for row in (evm.get("buyers") or [])[:3]:
        addr = row["Trade"]["OutcomeTrade"]["Buyer"]
        print(
            f"    {addr}  usd=${float(row['usd'] or 0):,.2f}  trades={int(row['trade_count'] or 0)}"
        )
    print("  sample seller rows:")
    for row in (evm.get("sellers") or [])[:3]:
        addr = row["Trade"]["OutcomeTrade"]["Seller"]
        print(
            f"    {addr}  usd=${float(row['usd'] or 0):,.2f}  trades={int(row['trade_count'] or 0)}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
