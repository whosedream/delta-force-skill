import unittest
from unittest.mock import Mock, patch

from PIL import Image

from scripts import auto_trade, desktop_runtime
from scripts.games import delta_force as game


def item(text, y, x=500):
    return {'text': text, 'box': {'x': x, 'y': y, 'width': 100, 'height': 24}}


LOBBY = [item('仓库', 65), item('特勤处', 65, 1000)]
SETTINGS = [item('游戏', 100), item('键盘&鼠标', 100, 700), item('Esc 返回', 1040)]
MARKET = [item('购买', 140), item('出售', 140, 700), item('Esc 返回', 1040)]
COMBAT = [item('继续游戏', 400), item('退出战局', 500)]
MODE_SELECT = [item('常驻', 55), item('精选', 55, 700), item('战役', 55, 900),
               item('烽火地带', 230), item('前往游玩', 985), item('选择', 1050)]
RECIPE_FILTERS = [item('价格', 119, 113), item('品质', 120, 247), item('全部类型', 119, 407)]
RECIPE_BACK = [item('Esc', 1053, 113), item('返回', 1050, 148)]
SELECTED_RECIPE = RECIPE_FILTERS + [item('参考价格', 219, 689)] + RECIPE_BACK
ACTIVE_RECIPE = SELECTED_RECIPE + [item('剩余时间 08:59:58', 700, 1600), item('中止', 950, 1700)]
FILL_LIST = [item('一键补齐清单', 152, 960), item('LED灯管', 380, 800),
             item('Esc', 943, 1375), item('返回', 942, 1419)]
SELL_MODAL = [item('上架物品', 251, 449), item('在售最低价', 339, 501),
              item('出售数量：1/2', 521, 1165), item('预期收入：', 697, 1240),
              item('Esc', 944, 937), item('返回', 941, 972)]


class VerifiedRecoveryTests(unittest.TestCase):
    def replay(self, frames):
        from contextlib import ExitStack
        with ExitStack() as stack:
            image = Image.new('RGB', (1920, 1080))
            stack.enter_context(patch.object(game, 'take_screenshot', side_effect=[str(i) for i in range(len(frames))]))
            stack.enter_context(patch.object(game, '_load_screenshot', return_value=image))
            stack.enter_context(patch.object(game, 'read_rapidocr_items', side_effect=[{'items': f} for f in frames]))
            # Manufacturing is positive only on the final frame, if requested.
            def overview(screenshot_path=None, ocr=None):
                return {'success': ocr.get('overview', False) if ocr else False,
                        'screenshotPath': screenshot_path, 'ocr': ocr or {}}
            stack.enter_context(patch.object(game, 'check_teqinchu_overview', side_effect=overview))
            keys = stack.enter_context(patch.object(game, 'press_key', return_value=True))
            clicks = stack.enter_context(patch.object(game, 'click', return_value=True))
            stack.enter_context(patch.object(game.time, 'sleep'))
            safe = stack.enter_context(patch.object(game, 'check_game_safe_for_automation', return_value={
                'safe': True, 'overview': {'success': True}}))
            result = game.ensure_manufacturing()
        return result, keys, clicks, safe

    def test_settings_requires_exactly_one_escape_then_verified_lobby_before_tab_click(self):
        result, keys, clicks, _ = self.replay([SETTINGS, LOBBY])
        self.assertTrue(result['safe'])
        keys.assert_called_once_with('esc')
        clicks.assert_called_once()

    def test_lobby_navbar_uses_zero_escape(self):
        result, keys, clicks, _ = self.replay([LOBBY])
        self.assertTrue(result['safe'])
        keys.assert_not_called()
        clicks.assert_called_once()

    def test_settings_to_combat_or_another_overlay_stops_without_further_input(self):
        for next_frame in (COMBAT, SETTINGS, MARKET, [item('未知', 500)]):
            with self.subTest(next_frame=next_frame):
                result, keys, clicks, safe = self.replay([SETTINGS, next_frame])
                self.assertFalse(result['safe'])
                self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
                keys.assert_called_once_with('esc')
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_nested_market_allows_second_escape_only_for_fresh_market_evidence(self):
        result, keys, clicks, _ = self.replay([MARKET, MARKET, LOBBY])
        self.assertTrue(result['safe'])
        self.assertEqual([c.args for c in keys.call_args_list], [('esc',), ('esc',)])
        clicks.assert_called_once()

    def test_nested_sell_modal_returns_through_market_with_two_escapes(self):
        self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), SELL_MODAL), 'market')
        result, keys, clicks, safe = self.replay([SELL_MODAL, MARKET, LOBBY])
        self.assertTrue(result['safe'])
        self.assertEqual([c.args for c in keys.call_args_list], [('esc',), ('esc',)])
        clicks.assert_called_once()
        safe.assert_called_once()

    def test_sell_modal_requires_price_markers_back_and_no_combat_markers(self):
        incomplete = [
            [item('上架物品', 251, 449), item('Esc', 944, 937), item('返回', 941, 972)],
            [item('上架物品', 251, 449), item('在售最低价', 339, 501)],
        ]
        for frame in incomplete:
            with self.subTest(frame=frame):
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'unknown')
        for marker in game.POPUP_COMBAT_MARKERS:
            with self.subTest(marker=marker):
                unsafe = SELL_MODAL + [item(marker, 500)]
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), unsafe), 'unsafe')
                result, keys, clicks, safe = self.replay([unsafe])
                self.assertFalse(result['safe'])
                keys.assert_not_called()
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_unknown_combat_or_non_top_tab_labels_never_send_input(self):
        for frame in (COMBAT, [item('特勤处', 500), item('仓库', 600)],
                      [item('游戏', 100), item('键盘&鼠标', 100)],
                      [item('特勤处', 65)], [item('购买', 500), item('Esc 返回', 1040)]):
            with self.subTest(frame=frame):
                result, keys, clicks, safe = self.replay([frame])
                self.assertFalse(result['safe'])
                keys.assert_not_called()
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_already_manufacturing_has_zero_inputs(self):
        with patch.object(game, 'check_teqinchu_overview', return_value={'success': True}) as overview, \
             patch.object(game, 'take_screenshot') as capture, patch.object(game, 'press_key') as keys, \
             patch.object(game, 'click') as click:
            self.assertTrue(game.ensure_manufacturing()['safe'])
        overview.assert_called_once()
        capture.assert_not_called()
        keys.assert_not_called()
        click.assert_not_called()

    def test_close_refuses_active_match_without_wm_close(self):
        with patch.object(desktop_runtime, 'assert_input_allowed'), \
             patch.object(desktop_runtime, 'check_game_size'), \
             patch('scripts.window.get_window_handle', return_value=1), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': False, 'reason': 'unsafe_not_in_lobby'}, create=True), \
             patch.object(game, 'check_game_safe_for_automation', return_value={'safe': False}), \
             patch.object(auto_trade, 'return_to_manufacturing', side_effect=RuntimeError('unsafe_not_in_lobby')), \
             patch('win32gui.PostMessage') as post:
            self.assertEqual(desktop_runtime.close_game(), {'closed': False, 'reason': 'unsafe_not_in_lobby'})
        post.assert_not_called()

    def test_low_level_overview_recovery_never_blindly_escapes(self):
        with patch.object(game, 'check_teqinchu_overview', return_value={'success': False}), \
             patch.object(game, 'check_teqinchu_idle_slot', return_value={'success': False}), \
             patch.object(game, 'click_text_by_ocr', return_value={'clicked': False}), \
             patch.object(game, 'click_button', return_value={'clicked': False}), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': False, 'reason': 'unsafe_not_in_lobby'}), \
             patch.object(game, 'press_key') as keys, patch.object(game.time, 'sleep'):
            idle, _ = game._ensure_teqinchu_overview()
        self.assertFalse(idle['success'])
        keys.assert_not_called()

    def test_market_entry_refuses_unknown_screen_without_escape(self):
        with patch.object(auto_trade, 'read_screen', return_value=(Image.new('RGB', (1920, 1080)), [], 'unknown.png')), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': False, 'reason': 'unsafe_not_in_lobby'}), \
             patch.object(game, 'press_key') as keys, patch.object(auto_trade.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
                auto_trade.open_market()
        keys.assert_not_called()


class StationRecipeNavigationTests(unittest.TestCase):
    replay = VerifiedRecoveryTests.replay

    def test_active_post_production_frames_are_recipe(self):
        for frame in (ACTIVE_RECIPE, SELECTED_RECIPE):
            with self.subTest(frame=frame):
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'recipe')

    def test_post_production_returns_to_verified_overview_with_one_escape(self):
        for frame in (ACTIVE_RECIPE, SELECTED_RECIPE):
            with self.subTest(frame=frame):
                result, keys, clicks, safe = self.replay([frame, LOBBY])
                self.assertTrue(result['safe'])
                self.assertTrue(result['overview']['success'])
                keys.assert_called_once_with('esc')
                clicks.assert_called_once()
                safe.assert_called_once()

    def test_scrolled_selected_recipe_frames_are_recipe(self):
        frames = [RECIPE_FILTERS + [item('参考价格', 219, 689), item('一键补齐', 930, 1600)] + RECIPE_BACK,
                  RECIPE_FILTERS + [item('参考价格税后价', 263, 718)] + RECIPE_BACK]
        for frame in frames:
            with self.subTest(frame=frame):
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'recipe')

    def test_nested_fill_modal_is_recipe_above_standard_bottom(self):
        self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), FILL_LIST), 'recipe')

    def test_nested_fill_modal_returns_through_station_with_two_escapes(self):
        result, keys, clicks, safe = self.replay([FILL_LIST, ACTIVE_RECIPE, LOBBY])
        self.assertTrue(result['safe'])
        self.assertTrue(result['overview']['success'])
        self.assertEqual([c.args for c in keys.call_args_list], [('esc',), ('esc',)])
        clicks.assert_called_once()
        safe.assert_called_once()

    def test_post_escape_mid_fade_in_reobserves_once_without_extra_escape(self):
        # Exact Round 122 screenshot_20261222_124927_401.png pattern: 3D right backdrop
        # rendered before left station cards fade in.
        fading = [item('回', 418, 1432), item('1.营疗部门', 631, 874), item('研发部门', 952, 1457)]
        result, keys, clicks, safe = self.replay([ACTIVE_RECIPE, fading, LOBBY])
        self.assertTrue(result['safe'])
        keys.assert_called_once_with('esc')
        clicks.assert_called_once()
        safe.assert_called_once()

    def test_post_escape_mid_fade_in_still_unknown_stops_without_extra_escape(self):
        fading = [item('回', 418, 1432), item('研发部门', 952, 1457)]
        result, keys, clicks, safe = self.replay([ACTIVE_RECIPE, fading, [item('未知', 500)]])
        self.assertFalse(result['safe'])
        self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
        keys.assert_called_once_with('esc')
        clicks.assert_not_called()
        safe.assert_not_called()

    def test_filters_and_back_without_detail_evidence_stay_unknown(self):
        frame = RECIPE_FILTERS + RECIPE_BACK
        self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'unknown')
        result, keys, clicks, safe = self.replay([frame])
        self.assertFalse(result['safe'])
        keys.assert_not_called()
        clicks.assert_not_called()
        safe.assert_not_called()

    def test_detail_and_back_without_two_top_left_filters_stay_unknown(self):
        filters = [[], RECIPE_FILTERS[:1], RECIPE_FILTERS[:1] * 2,
                   [item('价格', 119, 1200), item('品质', 120, 1350)],
                   [item('价格', 400, 113), item('品质', 400, 247)]]
        for labels in filters:
            with self.subTest(labels=labels):
                frame = labels + [item('参考价格', 219, 689)] + RECIPE_BACK
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'unknown')
                result, keys, clicks, safe = self.replay([frame])
                self.assertFalse(result['safe'])
                keys.assert_not_called()
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_combat_markers_veto_active_recipe_and_fill_modal(self):
        for frame in (ACTIVE_RECIPE, FILL_LIST):
            for marker in game.POPUP_COMBAT_MARKERS:
                with self.subTest(frame=frame, marker=marker):
                    unsafe_frame = frame + [item(marker, 500)]
                    self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), unsafe_frame), 'unsafe')
                    result, keys, clicks, safe = self.replay([unsafe_frame])
                    self.assertFalse(result['safe'])
                    keys.assert_not_called()
                    clicks.assert_not_called()
                    safe.assert_not_called()

    def test_settings_lobby_and_market_keep_priority_over_recipe(self):
        for frame, expected in ((SETTINGS, 'settings'), (LOBBY, 'lobby'), (MARKET, 'market')):
            with self.subTest(expected=expected):
                self.assertEqual(game.classify_navigation_screen(
                    Image.new('RGB', (1920, 1080)), frame + ACTIVE_RECIPE), expected)

    def test_fill_modal_with_dropped_leading_char_still_classifies_as_recipe(self):
        dropped_fill = [item('键补齐清单', 252, 518), item('Esc', 943, 936), item('返回', 942, 971)]
        self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), dropped_fill), 'recipe')
        result, keys, clicks, safe = self.replay([dropped_fill, ACTIVE_RECIPE, LOBBY])
        self.assertTrue(result['safe'])
        self.assertEqual(keys.call_count, 2)
        clicks.assert_called_once()


class PreLobbyRecognitionTests(unittest.TestCase):
    replay = VerifiedRecoveryTests.replay

    def test_verified_startup_screens_report_pre_lobby_without_input(self):
        frames = [MODE_SELECT, [item('烽火地带', 230), item('前往游玩', 985)],
                  [item('常驻', 55), item('精选', 55, 700), item('选择', 1050)],
                  [item('常驻', 55), item('战役', 55, 700), item('烽火地带', 230)],
                  [item('重返行动', 400), item('前往领取', 700), item('继续', 1040, 960)],
                  [item('登录即领', 300), item('前往参与', 700), item('继续', 1040, 960)],
                  [item('执勤报道', 300), item('跳过', 1040, 960)],
                  [item('GLOBAL THREAT INITIATIVE', 300), item('跳过', 1040, 960)],
                  [item('特別行动', 300), item('开始行动', 500), item('跳过', 1040, 960)],
                  [item('与三角洲行动网络断开', 400), item('确认重连', 600)],
                  [item('未见过的新活动海报', 300), item('前往领取', 700), item('继续', 1040, 960)]]
        for frame in frames:
            with self.subTest(frame=frame):
                self.assertEqual(game.classify_navigation_screen(Image.new('RGB', (1920, 1080)), frame), 'pre_lobby')
                result, keys, clicks, safe = self.replay([frame])
                self.assertFalse(result['safe'])
                self.assertEqual(result['reason'], 'pre_lobby_startup')
                self.assertEqual(result['detectedState'], 'pre_lobby')
                keys.assert_not_called()
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_incomplete_startup_markers_and_combat_stay_unsafe(self):
        frames = [[item('烽火地带', 300)], [item('前往游玩', 985)],
                  [item('常驻', 55), item('选择', 1050)],
                  [item('重返行动', 400), item('前往领取', 700)],
                  [item('前往领取', 700), item('继续', 500, 300)],
                  [item('执勤报道', 300)], MODE_SELECT + COMBAT]
        for frame in frames:
            with self.subTest(frame=frame):
                result, keys, clicks, safe = self.replay([frame])
                self.assertFalse(result['safe'])
                self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
                keys.assert_not_called()
                clicks.assert_not_called()
                safe.assert_not_called()

    def test_pre_lobby_after_settings_escape_does_not_start_recovery(self):
        result, keys, clicks, safe = self.replay([SETTINGS, MODE_SELECT])
        self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
        keys.assert_called_once_with('esc')
        clicks.assert_not_called()
        safe.assert_not_called()

    def test_close_on_pre_lobby_refuses_wm_close_and_never_advances_startup(self):
        with patch.object(desktop_runtime, 'assert_input_allowed'), patch.object(desktop_runtime, 'check_game_size'), \
             patch('scripts.window.get_window_handle', return_value=1), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': False, 'reason': 'pre_lobby_startup'}), \
             patch.object(desktop_runtime, 'ensure_game') as startup, patch('win32gui.PostMessage') as post:
            self.assertEqual(desktop_runtime.close_game(), {'closed': False, 'reason': 'unsafe_not_in_lobby'})
        startup.assert_not_called()
        post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
