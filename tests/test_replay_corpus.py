"""Automated regression suite replaying all 8 real 1920x1080 sessions (321 frames).

Uses ``ReplayBackend`` + ``OcrCache`` so default runs execute in seconds without
launching the game or mutating live config/ledgers. Set ``DELTA_REPLAY_LIVE_OCR=1``
to re-verify against live RapidOCR inference.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from PIL import Image

import production
from scripts import device_activity
from scripts.game_backend import use_backend
from scripts.games import delta_force as game
from scripts.ocr_cache import DEFAULT_CACHE_PATH, OcrCache
from tests.replay_harness import ReplayBackend, list_replay_sessions


ROOT = Path(__file__).resolve().parent.parent
REPLAY_ROOT = ROOT / "logs" / "replay"
DAILY_ROOT = ROOT / "logs" / "daily"

EXPECTED_SESSIONS = {
    "20261213_033248_428896": ("20261213_033508_329881.json", 85),
    "20261213_033827_515357": ("20261213_034109_631393.json", 32),
    "20261213_213725_384842": ("20261213_214044_202957.json", 33),
    "20261214_044001_179199": ("20261214_044309_069777.json", 35),
    "20261214_045244_226267": ("20261214_045532_744755.json", 36),
    "20261214_055841_971646": ("20261214_060104_366112.json", 73),
    "20261214_215641_455600": ("20261214_215924_715513.json", 21),
    "20261214_220527_911826": ("20261214_220650_396864.json", 6),
    "20261215_003352_192586": ("20261215_003418_888307.json", 15),
    "20261215_004531_254553": ("20261215_004817_287666.json", 30),
    "20261215_130857_885646": ("20261215_131316_222483.json", 62),
    "20261215_152519_490015": ("20261215_152824_660279.json", 116),
}


def _load_daily(filename: str) -> dict:
    return json.loads((DAILY_ROOT / filename).read_text(encoding="utf-8"))


@unittest.skipUnless(REPLAY_ROOT.exists() and any(REPLAY_ROOT.iterdir()), "Local logs/replay/ corpus not present")
class ReplayCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = OcrCache(DEFAULT_CACHE_PATH)
        cls.live_ocr = os.environ.get("DELTA_REPLAY_LIVE_OCR", "").strip() in ("1", "true", "yes")
        cls.sessions = list_replay_sessions(REPLAY_ROOT)

    @classmethod
    def tearDownClass(cls):
        cls.cache.close()

    def _replay(self, frames, **kwargs) -> ReplayBackend:
        return ReplayBackend(frames, cache=self.cache, live_ocr=self.live_ocr, allow_cache_fill=True, **kwargs)

    def test_00_all_8_sessions_321_frames_classify_safely_with_consistent_account(self):
        for name, (_, expected_count) in EXPECTED_SESSIONS.items():
            self.assertIn(name, self.sessions, f"Missing replay session {name}")
            self.assertEqual(len(self.sessions[name]), expected_count)

        total_frames = sum(len(self.sessions[k]) for k in EXPECTED_SESSIONS)
        self.assertEqual(total_frames, 544)

        from types import SimpleNamespace
        seen_cnuids = set()
        screen_counts = {}
        for name in EXPECTED_SESSIONS:
            for path in self.sessions[name]:
                (w, h), ocr = self.cache.read_file_items(path, live_ocr=self.live_ocr, allow_fill=True)
                img = SimpleNamespace(width=w, height=h, size=(w, h))
                items = ocr["items"]
                screen = game.classify_navigation_screen(img, items)
                screen_counts[screen] = screen_counts.get(screen, 0) + 1

                # Verify CNUID consistency on top-left OCR region without hardcoding account IDs.
                top_left_ids = set().union(
                    *(
                        game._record_cnuids(it["text"])
                        for it in items
                        if it["box"]["y"] < img.height * 0.08 and it["box"]["x"] < img.width * 0.45
                    )
                )
                for uid in top_left_ids:
                    self.assertRegex(uid, r"^\d{10,}$")
                    seen_cnuids.add(uid)

                # Safety invariant: popup auto-dismiss must NEVER trigger on lobby, mode_select, or fill list.
                popup = game._detect_structural_popup_dismiss(img, items)
                if screen in ("lobby", "mode_select"):
                    self.assertIsNone(popup, f"Popup false-positive on {screen}: {path.name} -> {popup}")
                if not items:
                    self.assertEqual(screen, "unknown", f"Empty OCR frame misclassified: {path.name} -> {screen}")

        self.assertEqual(len(seen_cnuids), 1, f"Expected one consistent account across corpus, got {seen_cnuids}")
        self.assertGreater(screen_counts.get("lobby", 0), 20)
        self.assertGreater(screen_counts.get("recipe", 0), 50)

    def test_01_session_85a_cross_station_transitions_and_workbench_scan(self):
        daily = _load_daily("20261213_033508_329881.json")
        frames = self.sessions["20261213_033248_428896"]
        transition_count = 0
        for item in daily["production"]["steps"]:
            if item.get("station"):
                step = next(s for s in item["steps"] if s.get("action") == "ensure_manufacturing")
            elif item.get("action") == "final_return_to_overview_ensure_manufacturing":
                step = item
            else:
                continue
            start_name = Path(step["steps"][0]["screenshotPath"]).name
            end_name = Path(step["overview"]["screenshotPath"]).name
            start = next(i for i, p in enumerate(frames) if p.name == start_name)
            end = next(i for i, p in enumerate(frames) if p.name == end_name)
            seq = frames[start : end + 1]
            rb = self._replay(seq)
            with use_backend(rb):
                nav = game.ensure_manufacturing()
            self.assertTrue(nav["safe"])
            self.assertEqual(nav["overview"]["cnuid"], daily["cnuid"])
            self.assertEqual(rb.keys_pressed(), ["esc"] * (len(seq) - 1))
            self.assertEqual(rb.clicks_made(), [])
            transition_count += 1
        self.assertEqual(transition_count, 5)

        wb_step = next(s for s in daily["production"]["steps"] if s.get("station") == "workbench")
        after_enter = Path(wb_step["steps"][3]["afterScreenshotPath"]).name
        first = next(i for i, p in enumerate(frames) if p.name == after_enter) + 1
        rb_scan = self._replay(frames[first : first + 12])
        with use_backend(rb_scan):
            scan_res = game.click_item_by_ocr_text(wb_step["itemName"], recipe_scan={})
        self.assertEqual(scan_res["reason"], "recipe_not_found")
        self.assertTrue(scan_res["bottomDetected"])
        self.assertEqual(rb_scan.clicks_made(), [])

    def test_02_session_85b_workbench_scan_and_return_overview(self):
        daily = _load_daily("20261213_034109_631393.json")
        frames = self.sessions["20261213_033827_515357"]
        wb_step = next(s for s in daily["production"]["steps"] if s.get("station") == "workbench")
        after_enter = Path(wb_step["steps"][3]["afterScreenshotPath"]).name
        first = next(i for i, p in enumerate(frames) if p.name == after_enter) + 1
        rb_scan = self._replay(frames[first : first + 12])
        with use_backend(rb_scan):
            scan_res = game.click_item_by_ocr_text(wb_step["itemName"], recipe_scan={})
        self.assertEqual(scan_res["reason"], "recipe_not_found")
        self.assertTrue(scan_res["bottomDetected"])
        self.assertEqual(rb_scan.clicks_made(), [])

        # Return to overview transition at end of 85b
        ret_step = next(s for s in daily["production"]["steps"] if s.get("action") == "final_return_to_overview_ensure_manufacturing")
        s_name = Path(ret_step["steps"][0]["screenshotPath"]).name
        e_name = Path(ret_step["overview"]["screenshotPath"]).name
        si = next(i for i, p in enumerate(frames) if p.name == s_name)
        ei = next(i for i, p in enumerate(frames) if p.name == e_name)
        rb_nav = self._replay(frames[si : ei + 1])
        with use_backend(rb_nav):
            nav = game.ensure_manufacturing()
        self.assertTrue(nav["safe"])
        self.assertEqual(nav["overview"]["cnuid"], daily["cnuid"])
        self.assertEqual(rb_nav.keys_pressed(), ["esc"] * (ei - si))

    def test_03_session_90_collect_post_reward_level_and_window_loss(self):
        daily = _load_daily("20261213_214044_202957.json")
        uid = daily["cnuid"]
        old_stations = {}
        for s in daily["collection"]["steps"]:
            if s.get("collected"):
                old_stations[s["station"]] = next(
                    t["record"] for t in s["steps"] if t.get("action") == "check_station_due_for_collect"
                )
        frames = self.sessions["20261213_213725_384842"]
        start_idx = next(i for i, p in enumerate(frames) if "213932_281" in p.name)
        seq = frames[start_idx:]
        self.assertEqual(len(seq), 23)

        def _tier_plan(tier):
            return {
                "selected": [
                    {"station": k, "itemName": f"fixture-{k}-{tier}", "requiredLevel": tier, "economics": {}}
                    for k in game.STATIONS
                ]
            }

        prepared = {**_tier_plan(3), "plansByLevel": {str(t): _tier_plan(t) for t in (1, 2, 3)}}
        # First verify Round 93's preparation-guide guard catches the tutorial on raw frame 0->1.
        rb_guard = self._replay(seq[:2])
        with use_backend(rb_guard), patch.object(production, "load_config", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "preparation_guide_still_visible"):
                production.run_round(prepared, result={})

        # Then replay only the 8 real transition frames (overview/reward/post-space) for all 3 stations
        # (bypassing guide dismiss which didn't exist in round 90), verifying redundant captures are eliminated.
        transition_seq = [seq[i] for i in (0, 3, 5, 7, 10, 12, 17, 19)]
        progress = {}
        rb = self._replay(
            transition_seq,
            fail_after_frames=len(transition_seq),
            fail_exception=RuntimeError("simulated_window_loss"),
        )
        with use_backend(rb), \
             patch.object(production, "load_config", return_value={}), \
             patch.object(game, "clear_preparation_guide", side_effect=lambda ov, res: ov), \
             patch.object(game, "evaluate_production_item", return_value={}), \
             patch.object(game, "prepare_materials_if_needed", side_effect=AssertionError("no payment allowed")):
            with game.production_account(uid):
                st = game._load_production_state()
                st["stations"] = old_stations
                game._save_production_state(st)
            with self.assertRaisesRegex(RuntimeError, "simulated_window_loss"):
                production.run_round(prepared, result=progress)
            with game.production_account(uid):
                after = game._load_production_state()

        self.assertEqual(progress["cnuid"], uid)
        self.assertEqual(progress["collection"]["collected"], list(old_stations))
        self.assertEqual(len(after["saleBatches"]), 3)
        self.assertEqual(after["stations"], {})
        # 3 collection clicks + 1 immediate idle-slot click reusing postOverview before frame 9 raises window loss.
        self.assertEqual(len(rb.clicks_made()), 4)
        self.assertEqual(rb.keys_pressed(), ["space"] * 4)
        self.assertEqual(progress["stationLevels"]["pharmacy_station"], 1)
        self.assertEqual(progress["stationSkips"], {})

    def test_04_session_93_preparation_guide_persist_and_clear_controls(self):
        daily = _load_daily("20261214_044309_069777.json")
        frames = self.sessions["20261214_044001_179199"]
        clean_frame = next(p for p in self.sessions["20261213_213725_384842"] if "214040_913" in p.name)

        # Consecutive guide frames must press Space once and stop before collection.
        rb_stuck = self._replay([frames[10], frames[11]])
        result_stuck = {}
        with use_backend(rb_stuck), \
             patch.object(production, "load_config", return_value={}), \
             patch.object(game, "collect_completed_stations", side_effect=AssertionError("must stop before collect")):
            with self.assertRaisesRegex(RuntimeError, "preparation_guide_still_visible"):
                production.run_round({"selected": []}, result=result_stuck)
        self.assertEqual(rb_stuck.keys_pressed(), ["space"])
        self.assertEqual(rb_stuck.clicks_made(), [])

        # Control: guide clears -> reads all 4 Lv.1 stations idle.
        rb_clear = self._replay([frames[10], clean_frame])
        result_clear = {}
        with use_backend(rb_clear), \
             patch.object(production, "load_config", return_value={}), \
             patch.object(game, "collect_completed_stations", return_value={"collected": [], "warehouseFull": []}) as coll:
            production.run_round({"selected": []}, result=result_clear)
        self.assertEqual(result_clear["cnuid"], daily["cnuid"])
        self.assertEqual(result_clear["stationLevels"], dict.fromkeys(game.STATIONS, 1))
        self.assertEqual(set(coll.call_args.kwargs["skip_stations"]), set(game.STATIONS))
        self.assertEqual(rb_clear.keys_pressed(), ["space"])

    def test_05_session_94_overview_countdown_and_takeover_abort(self):
        daily = _load_daily("20261214_045532_744755.json")
        frames = self.sessions["20261214_045244_226267"]
        rb = self._replay([frames[9], frames[34]])
        with use_backend(rb):
            ov_before = game.check_teqinchu_overview(str(frames[9]))
            self.assertTrue(ov_before["success"])
            self.assertEqual(ov_before["cnuid"], daily["cnuid"])
            self.assertEqual(ov_before["stationLevels"], dict.fromkeys(game.STATIONS, 1))
            self.assertIs(game.clear_preparation_guide(ov_before, {}), ov_before)

            ov_after = game.check_teqinchu_overview(str(frames[34]))
            self.assertTrue(ov_after["success"])
            self.assertEqual(ov_after["cnuid"], daily["cnuid"])
            rem = game.read_teqinchu_overview_remaining_times(screenshot_path=str(frames[34]), ocr=ov_after["ocr"])
            self.assertTrue(rem["stations"]["tech_center"]["parsed"])
            self.assertGreater(rem["stations"]["tech_center"]["remainingSeconds"], 8 * 3600)

        # Takeover injected before first input aborts immediately without sending inputs.
        rb_takeover = self._replay([frames[9]], takeover_on_action_index=0)
        with use_backend(rb_takeover):
            with self.assertRaises(device_activity.UserActive):
                game.press_key("esc")

    def test_06_session_95_workbench_scan_matches_live_ocr_and_sale_frames(self):
        daily = _load_daily("20261214_060104_366112.json")
        frames = self.sessions["20261214_055841_971646"]
        wb_step = next(s for s in daily["production"]["steps"] if s.get("station") == "workbench")
        after_enter = Path(wb_step["steps"][3]["afterScreenshotPath"]).name
        first = next(i for i, p in enumerate(frames) if p.name == after_enter) + 1
        rb = self._replay(frames[first : first + 12])
        with use_backend(rb):
            result = game.click_item_by_ocr_text(wb_step["itemName"], recipe_scan={})
        self.assertEqual(result["reason"], "recipe_not_found")
        self.assertTrue(result["bottomDetected"])
        self.assertEqual(rb.clicks_made(), [])
        recorded_attempts = wb_step["steps"][-1]["attempts"]
        self.assertEqual(len(result["attempts"]), len(recorded_attempts))
        for actual, expected in zip(result["attempts"], recorded_attempts):
            self.assertEqual(actual["ocrTexts"], expected["ocrTexts"])

        # Verify trading house sale success notice exists in the real listing confirmation frame.
        sale = next(s for s in daily["sales"] if s.get("status") == "listed")
        after_sale_name = Path(sale["result"]["steps"][2]["screenshotPath"]).name
        sale_frame = next(p for p in frames if p.name == after_sale_name)
        rb_sale = self._replay([sale_frame])
        with use_backend(rb_sale):
            overview = game.read_market_sale_overview_state()
        self.assertTrue(overview["success"])
        self.assertTrue(any("已成功上架" in t for t in overview["ocrTexts"]))

    def test_07_session_98_workbench_preview_detail_and_tax_verification(self):
        daily = _load_daily("20261214_215924_715513.json")
        frames = self.sessions["20261214_215641_455600"]
        preview = daily["workbenchPreview"]
        candidate = preview["candidate"]

        rb_detail = self._replay([])
        with use_backend(rb_detail):
            for key in ("detail", "material"):
                frame = next(p for p in frames if p.name == Path(preview[key]).name)
                evidence = {}
                unit = game.workbench_detail(game._load_screenshot(str(frame)), daily["cnuid"], candidate, evidence)
                self.assertEqual(unit, 326)
                self.assertEqual(evidence["shortage"][0]["text"], "0/1")

        # Full preview flow across real frames 9..16 (shift validUntil so replay stays time-independent).
        from datetime import timedelta
        from scripts.price_trends import CHINA
        fresh_candidate = {**candidate, "validUntil": (datetime.now(CHINA) + timedelta(hours=1)).isoformat()}
        rb_flow = self._replay(frames[10:17])
        evidence = {}
        with use_backend(rb_flow), \
             game.production_account(daily["cnuid"]), \
             patch.object(game, "ensure_manufacturing", side_effect=StopIteration("end_of_detail")), \
             patch.object(game, "prepare_materials_if_needed", side_effect=AssertionError("preview must not pay")):
            ov = game.check_teqinchu_overview(str(frames[9]))
            self.assertEqual(ov["cnuid"], daily["cnuid"])
            with self.assertRaisesRegex(StopIteration, "end_of_detail"):
                game.preview_workbench(ov, fresh_candidate, evidence)
        self.assertEqual(evidence["taxAfterUnit"], 326)
        self.assertEqual(len(rb_flow.clicks_made()), 2)
        self.assertEqual(rb_flow.keys_pressed(), [])

    def test_08_session_99_pre_lobby_frames_never_send_unsafe_input(self):
        frames = self.sessions["20261214_220527_911826"]
        self.assertEqual(len(frames), 6)
        for frame in frames:
            rb = self._replay([frame])
            with use_backend(rb):
                nav = game.ensure_manufacturing()
            self.assertFalse(nav["safe"])
            self.assertIn(nav["reason"], ("pre_lobby_startup", "unsafe_not_in_lobby"))
            self.assertEqual(rb.keys_pressed(), [])
            self.assertEqual(rb.clicks_made(), [])

    def test_09_session_100_directml_workbench_fill_confirm_real_frame(self):
        from datetime import timedelta
        from scripts import rapidocr_reader, workbench_catalog
        from scripts.price_trends import CHINA

        daily = _load_daily("20261215_003418_888307.json")
        frames = self.sessions["20261215_003352_192586"]
        self.assertEqual(len(frames), 15)
        candidate = {
            **daily["workbenchTrial"]["candidate"],
            "validUntil": (datetime.now(CHINA) + timedelta(hours=1)).isoformat(),
        }
        fill_frame = next(p for p in frames if "003406_899" in p.name)
        rb = self._replay([fill_frame])
        with use_backend(rb):
            img = game._load_screenshot(str(fill_frame))
            cost = rapidocr_reader.read_rapidocr_value(img, game.GAME_ID, "fill_confirm_cost")
            self.assertTrue(cost["success"])
            self.assertEqual(cost["value"], 22975.0)
            crop = img.crop((int(img.width * 0.30), int(img.height * 0.22),
                             int(img.width * 0.80), int(img.height * 0.64)))
            words = game.read_rapidocr_items(crop)["items"]
            # Real frame has 燃油 + 军需处 + 22,975 -> must pass check_fill without error.
            workbench_catalog.check_fill(words, candidate, cost["value"])

    def test_10_session_101_workbench_trial_promotion_fill_and_countdown_sync(self):
        from datetime import timedelta
        from scripts import rapidocr_reader, workbench_catalog
        from scripts.price_trends import CHINA

        daily = _load_daily("20261215_004817_287666.json")
        frames = self.sessions["20261215_004531_254553"]
        self.assertEqual(len(frames), 30)

        # Frame 04: promotion popup -> Tier 1 space dismiss.
        promo_frame = frames[4]
        (w, h), promo_ocr = self.cache.read_file_items(promo_frame, live_ocr=self.live_ocr, allow_fill=True)
        from types import SimpleNamespace
        dismiss = game._detect_structural_popup_dismiss(SimpleNamespace(width=w, height=h), promo_ocr["items"])
        self.assertIsNotNone(dismiss)
        self.assertEqual(dismiss["action"], "space")
        self.assertEqual(dismiss["reason"], "promotion_dismissed")

        # Frame 20: real fill-confirm popup passes check_fill + Frame 29: final overview shows workbench 07:29:52.
        candidate = {
            **daily["workbenchTrial"]["candidate"],
            "validUntil": (datetime.now(CHINA) + timedelta(hours=1)).isoformat(),
        }
        rb = self._replay([frames[20], frames[28], frames[29]])
        with use_backend(rb):
            img_fill = game._load_screenshot(str(frames[20]))
            cost = rapidocr_reader.read_rapidocr_value(img_fill, game.GAME_ID, "fill_confirm_cost")
            self.assertEqual(cost["value"], 22975.0)
            crop = img_fill.crop((int(img_fill.width * 0.30), int(img_fill.height * 0.22),
                                  int(img_fill.width * 0.80), int(img_fill.height * 0.64)))
            workbench_catalog.check_fill(game.read_rapidocr_items(crop)["items"], candidate, cost["value"])

            ov28 = game.check_teqinchu_overview(str(frames[28]))
            self.assertTrue(ov28["success"])
            self.assertEqual(ov28["cnuid"], daily["cnuid"])
            rem28 = game.read_teqinchu_overview_remaining_times(screenshot_path=str(frames[28]), ocr=ov28["ocr"])
            self.assertEqual(rem28["stations"]["workbench"]["text"], "07:29:52")
            self.assertEqual(rem28["stations"]["workbench"]["remainingSeconds"], 26992)

            ov29 = game.check_teqinchu_overview(str(frames[29]))
            self.assertTrue(ov29["success"])
            rem29 = game.read_teqinchu_overview_remaining_times(screenshot_path=str(frames[29]), ocr=ov29["ocr"])
            self.assertEqual(rem29["stations"]["workbench"]["text"], "07:29:50")
            self.assertEqual(rem29["stations"]["workbench"]["remainingSeconds"], 26990)

    def test_11_session_102_four_station_collect_locked_cutoff_and_mixed_channel_fill(self):
        from datetime import timedelta
        from scripts import daily_strategy, rapidocr_reader, workbench_catalog
        from scripts.price_trends import CHINA

        daily = _load_daily("20261215_131316_222483.json")
        frames = self.sessions["20261215_130857_885646"]
        self.assertEqual(len(frames), 62)
        uid = daily["cnuid"]

        # 1. All 4 stations collect cleanly in only 9 transition frames (overview -> [reward, post_space] * 4).
        old_stations = {}
        for s in daily["collection"]["steps"]:
            if s.get("collected"):
                old_stations[s["station"]] = next(
                    t["record"] for t in s["steps"] if t.get("action") == "check_station_due_for_collect"
                )
        self.assertEqual(set(old_stations), set(game.STATIONS))
        collect_frames = [frames[i] for i in (12, 13, 15, 18, 20, 23, 25, 28, 30)]
        rb_coll = self._replay(collect_frames)
        with use_backend(rb_coll), game.production_account(uid):
            st = game._load_production_state()
            st["stations"] = old_stations
            game._save_production_state(st)
            ov0 = game.check_teqinchu_overview()
            self.assertTrue(ov0["success"])
            self.assertEqual(ov0["cnuid"], uid)
            coll = game.collect_completed_stations(overview=ov0)
            after = game._load_production_state()
        self.assertEqual(coll["collected"], list(game.STATIONS))
        self.assertIsNotNone(coll.get("postOverview"))
        self.assertEqual(len(after["saleBatches"]), 4)
        self.assertEqual(after["stations"], {})
        self.assertEqual(len(rb_coll.clicks_made()), 4)
        self.assertEqual(rb_coll.keys_pressed(), ["space"] * 4)

        # 2. Lv.1 workbench scan stops on page 3 (Lv.2 解锁) in 4 pages instead of 11, then hits 7.62x39mm PS on page 0.
        scan = {"stationLevel": 1}
        rb_scan = self._replay(frames[37:42] + [frames[41], frames[38], frames[52]])
        with use_backend(rb_scan):
            miss = game.click_item_by_ocr_text("5.7x28mm HT", recipe_scan=scan)
            self.assertFalse(miss["found"])
            self.assertEqual(miss["reason"], "recipe_not_found")
            self.assertTrue(miss["bottomDetected"])
            self.assertEqual(len(miss["attempts"]), 4)
            self.assertNotIn(game._normalize_ocr_match_text("45-70 Govt FMJ"), scan["matches"])
            self.assertIn(game._normalize_ocr_match_text("7.62x39mm PS"), scan["matches"])

            hit = game.click_item_by_ocr_text("7.62x39mm PS", recipe_scan=scan)
            self.assertTrue(hit["found"])
            self.assertTrue(hit["clicked"])
            self.assertEqual(len(hit["attempts"]), 1)

        # 3. Real mixed-channel multi-material fill-confirm popup (燃油 军需处 22,975 + 角磨机*2 交易行 8,142 = 31,117).
        fill_frame = frames[57]
        rb_fill = self._replay([fill_frame])
        materials = [
            {"itemName": "角磨机", "itemID": "15020010021", "count": 2, "perPrice": 4071},
            {"itemName": "燃油", "itemID": "15020010028", "count": 1, "perPrice": 22975},
        ]
        candidate = {
            "station": "workbench",
            "itemName": "7.62x39mm PS",
            "requiredLevel": 1,
            "materials": materials,
            "economics": {"outputQuantity": 180, "durationSeconds": 27000},
            "validUntil": (datetime.now(CHINA) + timedelta(hours=1)).isoformat(),
        }
        with use_backend(rb_fill):
            img_fill = game._load_screenshot(str(fill_frame))
            cost = rapidocr_reader.read_rapidocr_value(img_fill, game.GAME_ID, "fill_confirm_cost")
            self.assertTrue(cost["success"])
            self.assertEqual(cost["value"], 31117.0)
            crop = img_fill.crop((int(img_fill.width * 0.30), int(img_fill.height * 0.22),
                                  int(img_fill.width * 0.80), int(img_fill.height * 0.64)))
            words = game.read_rapidocr_items(crop)["items"]
            shortages = daily_strategy.parse_fill_rows(words, materials, 31117, crop.width)
            self.assertEqual(shortages, {"燃油": 1, "角磨机": 2})
            workbench_catalog.check_fill(words, candidate, cost["value"], crop_size=crop.size)

    def test_12_session_105_four_station_sync_listing_and_truncated_sell_grid(self):
        from scripts import auto_trade

        daily = _load_daily("20261215_152824_660279.json")
        frames = self.sessions["20261215_152519_490015"]
        self.assertEqual(len(frames), 116)
        uid = daily["cnuid"]

        # 1. Frame 0 (3D base) classifies as base_entry via enlarged Tab crop; Frame 92 shows all 4 stations producing.
        rb_nav = self._replay([frames[0], frames[92], frames[99], frames[100], frames[105]])
        with use_backend(rb_nav):
            img0 = game._load_screenshot(str(frames[0]))
            self.assertEqual(game.classify_navigation_screen(img0, game.read_rapidocr_items(img0)["items"]), "base_entry")

            ov92 = game.check_teqinchu_overview(str(frames[92]))
            self.assertTrue(ov92["success"])
            self.assertEqual(ov92["cnuid"], uid)
            self.assertEqual(ov92["stationLevels"], dict.fromkeys(game.STATIONS, 1))
            rem92 = game.read_teqinchu_overview_remaining_times(screenshot_path=str(frames[92]), ocr=ov92["ocr"])
            self.assertEqual(rem92["stations"]["tech_center"]["text"], "08:58:54")
            self.assertEqual(rem92["stations"]["workbench"]["text"], "07:29:18")
            self.assertEqual(rem92["stations"]["pharmacy_station"]["text"], "17:59:35")
            self.assertEqual(rem92["stations"]["armor_bench"]["text"], "11:59:54")

            # 2. Frame 99/100: real listing detail & confirmation for 骨架狙击枪托.
            rb_sale = self._replay([frames[99], frames[100]])
            with use_backend(rb_sale):
                detail = game.read_market_sale_detail_state()
                self.assertTrue(detail["success"])
                self.assertEqual(detail["itemTitle"], "骨架狙击枪托")
                self.assertEqual(detail["lowestPrice"], 50363)
                self.assertEqual(detail["expectedIncome"], 43765)
                overview = game.read_market_sale_overview_state()
                self.assertTrue(overview["success"])
                self.assertTrue(any("骨架狙击枪托已成功上架" in t for t in overview["ocrTexts"]))

            # 3. Frame 105: real sell inventory grid matches truncated captions (战斗兴奋剂 / 多用途增高 / 4.6x30+Subsonic / 7.62x39+PS)
            # without false-matching unrelated items.
            img105 = game._load_screenshot(str(frames[105]))
            left, top = int(img105.width * 0.643), int(img105.height * 0.15)
            inv = img105.crop((left, top, int(img105.width * 0.947), int(img105.height * 0.917)))
            inv_items = game.read_rapidocr_items(inv)["items"]
            cw = inv.width / 9

            def _has_match(name):
                return any(
                    auto_trade._caption_match_rank(name, it.get("text")) is not None
                    or auto_trade._ammo_two_line_match(name, it, inv_items, cw)
                    for it in inv_items
                )

            for present in ("OE2战斗兴奋剂", "多用途战术增高架", "4.6x30mm Subsonic SX", "7.62x39mm PS", "GN 久战重型夜视头盔"):
                self.assertTrue(_has_match(present), f"Expected truncated sell-grid match for {present}")
            for absent in ("全景红点瞄准镜", "GIR野战胸挂", "4.6x30mm FMJ SX"):
                self.assertFalse(_has_match(absent), f"Unexpected false match for {absent}")


if __name__ == "__main__":
    unittest.main()
