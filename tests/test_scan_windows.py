"""掃描窗口 CRUD —— 趨勢頁「資料範圍」清單裡屬於掃描那一半。

這些窗口以前是 ui/index.html 的 TREND_SCOPES 常數，改不了標題也刪不掉；
現在和追蹤看板合併成同一份可改名、可刪除的清單，端點行為就是使用者看到的行為，
所以這裡把「哪些能改、哪些擋掉」直接釘住。

DB 隔離刻意放在 setUpClass 而不是模組層：pytest 一個行程跑完所有測試檔，
在 import 時改 database.engine 會讓同批的 test_scan_fullyear 讀到空的
airports 表而整批失敗。這裡改完在 tearDownClass 還原。
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))

import database  # noqa: E402
import api  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class ScanWindowApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = (database.engine, database.DATA_DIR, database.DB_PATH)
        cls._tmp = tempfile.mkdtemp(prefix="flightclaw-scanwindows-")
        database.DATA_DIR = cls._tmp
        database.DB_PATH = os.path.join(cls._tmp, "flights.db")
        # AIRPORTS_CSV 不動 —— 機場種子資料是 repo 裡的檔案，不是這個暫存 DB 的一部分。
        database.engine = create_engine(
            f"sqlite:///{database.DB_PATH}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        event.listen(
            database.engine, "connect",
            lambda conn, _rec: conn.execute("PRAGMA journal_mode=WAL"),
        )
        database.init_db()
        cls.client = TestClient(api.app)

    @classmethod
    def tearDownClass(cls):
        database.engine.dispose()
        database.engine, database.DATA_DIR, database.DB_PATH = cls._saved
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _windows(self):
        return self.client.get("/api/scan-windows").json()

    def test_seeded_with_the_two_windows_that_used_to_be_constants(self):
        names = {w["id"]: w for w in self._windows()}
        self.assertIn("lny", names)
        self.assertIn("year", names)
        self.assertEqual(names["lny"]["start"], "2027-01-29")
        self.assertEqual(names["lny"]["end"], "2027-02-14")
        self.assertEqual(names["lny"]["days"], 17)
        self.assertEqual(names["year"]["kind"], "rolling")

    def test_rolling_window_range_is_recomputed_not_stored(self):
        """滾動窗口的起訖日是每次查詢現算的，所以 DB 裡不該有固定日期。"""
        with database.get_session() as s:
            row = s.get(database.ScanWindow, "year")
            self.assertIsNone(row.start)
            self.assertIsNone(row.end)
        served = next(w for w in self._windows() if w["id"] == "year")
        from datetime import date, timedelta

        self.assertEqual(served["start"], (date.today() + timedelta(days=1)).isoformat())
        self.assertEqual(served["days"], 365)

    def test_create_rename_and_delete_a_window(self):
        r = self.client.post(
            "/api/scan-windows",
            json={"name": "清明連假", "start": "2027-04-01", "end": "2027-04-08"},
        )
        self.assertEqual(r.status_code, 201)
        wid = r.json()["id"]
        self.assertEqual(r.json()["days"], 8)

        r = self.client.patch(f"/api/scan-windows/{wid}", json={"name": "清明四天"})
        self.assertEqual(r.json()["name"], "清明四天")

        r = self.client.patch(
            f"/api/scan-windows/{wid}", json={"start": "2027-04-02", "end": "2027-04-05"}
        )
        self.assertEqual(r.json()["days"], 4)

        self.assertEqual(self.client.delete(f"/api/scan-windows/{wid}").status_code, 200)
        self.assertNotIn(wid, [w["id"] for w in self._windows()])

    def test_builtin_rolling_window_can_be_renamed_but_not_deleted(self):
        """滾動窗口是 04:30 掃描唯一的完整視角 —— 刪掉就看不到全貌。"""
        self.assertEqual(
            self.client.patch("/api/scan-windows/year", json={"name": "全年低價"}).status_code, 200
        )
        r = self.client.delete("/api/scan-windows/year")
        self.assertEqual(r.status_code, 400)
        self.assertIn("不能刪除", r.json()["detail"])
        self.assertIn("year", [w["id"] for w in self._windows()])
        self.client.patch("/api/scan-windows/year", json={"name": "未來一年"})

    def test_rolling_window_rejects_manual_dates(self):
        r = self.client.patch(
            "/api/scan-windows/year", json={"start": "2027-01-01", "end": "2027-02-01"}
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("滾動窗口", r.json()["detail"])

    def test_validation(self):
        self.assertEqual(
            self.client.post("/api/scan-windows", json={"name": "  ", "start": "2027-01-01", "end": "2027-01-02"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/scan-windows", json={"name": "壞日期", "start": "2027-13-99", "end": "2027-01-02"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/scan-windows", json={"name": "倒著來", "start": "2027-05-01", "end": "2027-04-01"}).status_code,
            400,
        )
        self.assertEqual(self.client.delete("/api/scan-windows/nope").status_code, 404)

    def test_deleting_a_window_leaves_scan_data_untouched(self):
        """刪窗口只是拿掉一個鏡頭 —— 和刪看板不同，price_history 一列都不會少。"""
        with database.get_session() as s:
            s.add(database.TrackedFlight(id="TPE-NRT-2027-04-03-OW", origin="TPE",
                                         destination="NRT", date="2027-04-03"))
            s.flush()
            s.add(database.PriceHistory(flight_id="TPE-NRT-2027-04-03-OW", best_price=9000.0))
            s.commit()
            before = s.query(database.PriceHistory).count()

        wid = self.client.post(
            "/api/scan-windows",
            json={"name": "涵蓋那筆掃描的窗口", "start": "2027-04-01", "end": "2027-04-08"},
        ).json()["id"]
        self.client.delete(f"/api/scan-windows/{wid}")

        with database.get_session() as s:
            self.assertEqual(s.query(database.PriceHistory).count(), before)


if __name__ == "__main__":
    unittest.main()
