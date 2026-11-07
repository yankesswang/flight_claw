"""行程版本紀錄（像 git 一樣可以回頭）。

版本的邊界不是一次 API 呼叫，是一段編輯累積下來的結果 —— 下面每一個 case
對應設計裡的一條規則：

  * 一段編輯裡的好幾次 mutation 只開一版，不是各自一版
  * 封版的訊息要講得出「改了什麼」，而且落地存著
  * 閒置太久之後的下一個動作要另外開一版，不要跟舊的混在一起
  * 復原是新增一版（git revert），不是倒退改寫歷史
  * 只復原一天不能連累其他天後來的手動調整
  * 復原之後 locked 這種欄位要原樣回來，不是被重建流程漏掉
  * 旅程被刪掉時，它的版本紀錄要跟著清掉
"""

import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import itinerary  # noqa: E402
import itinerary_versions as iv  # noqa: E402
import trips  # noqa: E402
from itinerary_models import ItineraryVersion  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT, LON = 35.0, 135.7


class VersionsBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-itinver-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self):
        trip = trips.create("TPE", "KIX", "2027-02-01", "2027-02-04", name="版本測試")
        itinerary.ensure_days(trip["id"])
        return trip["id"]

    def sealed(self, trip_id):
        return [v for v in iv.list_versions(trip_id) if not v["open"]]

    def backdate_open_version(self, trip_id, minutes):
        """把目前開著的版本的 `last_mutation_at` 往前推，模擬閒置。"""
        with database.get_session() as session:
            row = session.query(ItineraryVersion).filter(
                ItineraryVersion.trip_id == trip_id,
                ItineraryVersion.sealed_at.is_(None)).one()
            row.last_mutation_at = iv._utcnow() - timedelta(minutes=minutes)
            session.commit()


class OpenAndSeal(VersionsBase):
    def test_no_touch_means_no_history(self):
        """直接呼叫 itinerary.* 不經過 touch()，不會憑空長出版本 —— 版本只在
        有人明講「這是一次使用者動作」的時候才開始記。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "清水寺", day_index=1, lat=LAT, lon=LON)
        self.assertEqual(iv.list_versions(trip_id), [])

    def test_a_burst_of_edits_opens_only_one_version(self):
        """拖一次順序、改一個備註、加一個點——一段編輯裡好幾次 touch() 要收斂成
        同一版，不是各自開一版。逐筆入史會讓「回到之前」變成在幾十筆裡自己找。"""
        trip_id = self.make_trip()
        for _ in range(5):
            iv.touch(trip_id, "edit")
            itinerary.update_day(trip_id, 1, note="這天下雨")
        versions = iv.list_versions(trip_id)
        self.assertEqual(len(versions), 1)
        self.assertTrue(versions[0]["open"])

    def test_seal_writes_a_human_readable_message(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "清水寺", day_index=1, lat=LAT, lon=LON)
        sealed = iv.seal(trip_id)
        self.assertIsNotNone(sealed)
        self.assertFalse(sealed["open"])
        self.assertIn("清水寺", sealed["message"])

    def test_sealing_with_nothing_open_is_a_noop(self):
        trip_id = self.make_trip()
        self.assertIsNone(iv.seal(trip_id))

    def test_idle_gap_seals_the_stale_version_before_opening_a_new_one(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "金閣寺", day_index=1, lat=LAT, lon=LON)
        self.backdate_open_version(trip_id, minutes=45)  # > IDLE_SEAL_AFTER

        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "龍安寺", day_index=1, lat=LAT, lon=LON)

        versions = iv.list_versions(trip_id)
        self.assertEqual(len(versions), 2)
        old, new = versions[1], versions[0]  # 新到舊
        self.assertFalse(old["open"])
        self.assertIn("金閣寺", old["message"])
        self.assertTrue(new["open"])


class Checkpoint(VersionsBase):
    def test_checkpoint_separates_prior_edits_from_the_risky_action(self):
        """危險動作（generate/schedule_all）前後各留一版：按下去之前的手動編輯
        不能跟這次動作混成同一筆歷史。"""
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "手排的點", day_index=1, lat=LAT, lon=LON)

        with iv.checkpoint(trip_id, "agent_generate"):
            itinerary.add_item(trip_id, "AI 排的點", day_index=2, lat=LAT, lon=LON)

        versions = self.sealed(trip_id)
        self.assertEqual(len(versions), 2)
        newest, prior = versions[0], versions[1]
        self.assertEqual(newest["trigger"], "agent_generate")
        self.assertIn("AI 排的點", newest["message"])
        self.assertEqual(prior["trigger"], "edit")
        self.assertIn("手排的點", prior["message"])

    def test_checkpoint_seals_even_when_the_action_raises(self):
        trip_id = self.make_trip()
        with self.assertRaises(ValueError):
            with iv.checkpoint(trip_id, "agent_generate"):
                itinerary.add_item(trip_id, "排到一半", day_index=1, lat=LAT, lon=LON)
                raise ValueError("模擬生成失敗")
        versions = self.sealed(trip_id)
        self.assertEqual(len(versions), 1)
        self.assertIn("排到一半", versions[0]["message"])


class Revert(VersionsBase):
    def test_revert_whole_trip_to_an_earlier_version(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "西", day_index=1, lat=LAT, lon=LON)
        v1 = iv.seal(trip_id)

        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "東", day_index=1, lat=LAT, lon=LON + 0.1)
        iv.seal(trip_id)

        names_before = sorted(i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"])
        self.assertEqual(names_before, ["東", "西"])

        result = iv.revert(trip_id, v1["seq"])
        self.assertIsNotNone(result)
        self.assertEqual(result["trigger"], "revert")

        names_after = sorted(i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"])
        self.assertEqual(names_after, ["西"])

    def test_revert_creates_new_history_instead_of_rewriting_it(self):
        """git revert 語意：復原長出新的一版，不砍掉被復原的那一版或中間的紀錄。"""
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "A", day_index=1, lat=LAT, lon=LON)
        v1 = iv.seal(trip_id)
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "B", day_index=1, lat=LAT, lon=LON)
        iv.seal(trip_id)

        iv.revert(trip_id, v1["seq"])

        seqs = [v["seq"] for v in iv.list_versions(trip_id)]
        self.assertEqual(len(seqs), 3)  # v1、v2、revert 都還在
        self.assertEqual(seqs, sorted(seqs, reverse=True))

    def test_revert_one_day_leaves_other_days_untouched(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "Day1-A", day_index=1, lat=LAT, lon=LON)
        itinerary.add_item(trip_id, "Day2-A", day_index=2, lat=LAT, lon=LON)
        v1 = iv.seal(trip_id)

        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "Day1-B", day_index=1, lat=LAT, lon=LON)
        itinerary.add_item(trip_id, "Day2-B", day_index=2, lat=LAT, lon=LON)
        iv.seal(trip_id)

        iv.revert(trip_id, v1["seq"], day_index=1)

        plan = itinerary.plan(trip_id)
        day1 = next(d for d in plan["days"] if d["day_index"] == 1)
        day2 = next(d for d in plan["days"] if d["day_index"] == 2)
        self.assertEqual([i["name"] for i in day1["items"]], ["Day1-A"])
        self.assertEqual(
            sorted(i["name"] for i in day2["items"]), ["Day2-A", "Day2-B"])

    def test_revert_restores_locked_flag(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        pin = itinerary.add_item(
            trip_id, "釘住的點", day_index=1, lat=LAT, lon=LON, locked=True)
        v1 = iv.seal(trip_id)

        iv.touch(trip_id, "edit")
        itinerary.update_item(pin["id"], locked=False)
        itinerary.add_item(trip_id, "別的點", day_index=1, lat=LAT, lon=LON)
        iv.seal(trip_id)

        iv.revert(trip_id, v1["seq"])

        restored = next(i for i in itinerary.plan(trip_id)["days"][0]["items"]
                        if i["name"] == "釘住的點")
        self.assertTrue(restored["locked"])

    def test_revert_to_unknown_version_returns_none(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "X", day_index=1, lat=LAT, lon=LON)
        iv.seal(trip_id)
        self.assertIsNone(iv.revert(trip_id, 999))


class Purge(VersionsBase):
    def test_purging_a_trip_clears_its_versions(self):
        trip_id = self.make_trip()
        iv.touch(trip_id, "edit")
        itinerary.add_item(trip_id, "X", day_index=1, lat=LAT, lon=LON)
        iv.seal(trip_id)
        self.assertEqual(len(iv.list_versions(trip_id)), 1)

        itinerary.purge(trip_id)
        self.assertEqual(iv.list_versions(trip_id), [])


if __name__ == "__main__":
    unittest.main()
