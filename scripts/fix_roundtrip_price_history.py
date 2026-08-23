#!/usr/bin/env python3
"""Repair round-trip price history written before the double-count fix.

Until the fix, every round-trip price was recorded as ``outbound.price +
inbound.price``. Google prices a round trip on BOTH legs — the outbound entry
carries the cheapest total reachable with that outbound and the return entry
carries the total for that pairing — and Google's first return option is
consistently the cheapest one, so the two figures were identical and the stored
value is exactly twice the real fare. (Verified 5/5 on live TPE→KIX/NRT/ICN/SIN
round trips: OLD/NEW == 2.0000.)

Only rows belonging to tracked flights with a return_date are touched; one-way
rows (``%-OW``) were always correct and are left alone.

    python3 scripts/fix_roundtrip_price_history.py            # dry run
    python3 scripts/fix_roundtrip_price_history.py --apply    # rewrite (makes a backup first)
"""

import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "flightclaw", "data", "flights.db")

# Rows written on or after this date already use the corrected formula.
CUTOFF = os.environ.get("FIX_CUTOFF", datetime.now().strftime("%Y-%m-%d"))

SELECT_SCOPE = """
    FROM price_history ph
    JOIN tracked_flights t ON t.id = ph.flight_id
    WHERE t.return_date IS NOT NULL AND t.return_date <> ''
      AND ph.best_price IS NOT NULL AND ph.best_price > 0
      AND date(ph.timestamp) < ?
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="實際寫入（預設只試算）")
    parser.add_argument("--db", default=DB_PATH)
    args = parser.parse_args()

    if not os.path.exists(args.db):
        sys.exit(f"找不到資料庫: {args.db}")

    conn = sqlite3.connect(args.db)
    try:
        rows, flights, lo, hi = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT ph.flight_id), MIN(ph.best_price), MAX(ph.best_price)"
            + SELECT_SCOPE,
            (CUTOFF,),
        ).fetchone()

        if not rows:
            print(f"沒有 {CUTOFF} 之前的來回價格記錄需要修正。")
            return

        print(f"資料庫       : {args.db}")
        print(f"修正範圍     : timestamp < {CUTOFF} 的來回票（單程 -OW 不動）")
        print(f"受影響       : {rows:,} 筆記錄 / {flights:,} 條追蹤航線")
        print(f"現值區間     : {lo:,.0f} — {hi:,.0f}")
        print(f"修正後       : {lo / 2:,.0f} — {hi / 2:,.0f}  （全部除以 2）")

        by_board = conn.execute(
            "SELECT t.board, COUNT(*)" + SELECT_SCOPE + " GROUP BY t.board ORDER BY 2 DESC",
            (CUTOFF,),
        ).fetchall()
        print("\n各版面:")
        for board, n in by_board:
            print(f"  {board or '(無)':<14} {n:>8,}")

        if not args.apply:
            print("\n這是試算。確認無誤後加 --apply 實際寫入。")
            return

        backup = f"{args.db}.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(args.db, backup)
        print(f"\n已備份至 {backup}")

        cur = conn.execute(
            """
            UPDATE price_history
               SET best_price = round(best_price / 2.0, 2)
             WHERE id IN (SELECT ph.id """ + SELECT_SCOPE + ")",
            (CUTOFF,),
        )
        conn.commit()
        print(f"已修正 {cur.rowcount:,} 筆記錄。")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
