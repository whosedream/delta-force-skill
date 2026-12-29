import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from PIL import Image

from scripts import desktop_runtime as desktop
from scripts.games import delta_force as game
from scripts.games import wegame_delta_force as launcher


class DesktopRuntimeTests(unittest.TestCase):
    def test_launcher_capture_moves_offscreen_window_before_reading_client_bounds(self):
        import win32api, win32con
        for rect, moves in (((-1062, 674, 1037, 1754), 1), ((0, 245, 2100, 1325), 0)):
            with self.subTest(rect=rect), \
                 patch.object(launcher, '_activate_hwnd', return_value=True), \
                 patch.object(launcher.win32gui, 'GetWindowRect', return_value=rect), \
                 patch.object(win32api, 'MonitorFromWindow', return_value=1), \
                 patch.object(win32api, 'GetMonitorInfo', return_value={'Work': (0, 0, 2560, 1528)}), \
                 patch.object(launcher.win32gui, 'SetWindowPos') as move, \
                 patch.object(launcher, 'get_window_client_rect_dwm', return_value=(0, 448, 2099, 1528)) as bounds, \
                 patch.object(launcher, 'capture_screen_rect', return_value='pixels'), \
                 patch.object(launcher.time, 'sleep'):
                self.assertEqual(launcher._capture_hwnd(1)[0], 'pixels')
                self.assertEqual(move.call_count, moves)
                if moves:
                    move.assert_called_once_with(1, 0, 0, 448, 0, 0,
                        win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
                bounds.assert_called_once_with(1)

    def test_network_disconnect_reconnects_once_then_verifies_lobby(self):
        disconnected = {'success': False, 'ocrTexts': ['与三角洲行动网络断开，是否尝试再次连接', '确认重连']}
        with patch.object(desktop, 'settings', return_value=self.options), \
             patch.object(desktop, 'validate_paths', return_value=(Path('launcher.exe'), Path('client.exe'))), \
             patch('scripts.window.get_window_info', return_value={'width': 1920, 'height': 1080}), \
             patch.object(desktop, 'check_game_size'), \
             patch.object(game, 'enter_game_by_tab_prompt', side_effect=[disconnected, {'success': True}]), \
             patch.object(game, 'click_text_by_ocr', return_value={'clicked': True}) as click, \
             patch.object(desktop.time, 'sleep'):
            self.assertTrue(desktop.ensure_game()['enteredLobby'])
        click.assert_called_once_with('确认重连', capture_after=False)

    def test_repeated_network_disconnect_fails_before_round_timeout(self):
        disconnected = {'success': False, 'ocrTexts': ['与三角洲行动网络断开，是否尝试再次连接', '确认重连']}
        with patch.object(desktop, 'settings', return_value=self.options), \
             patch.object(desktop, 'validate_paths', return_value=(Path('launcher.exe'), Path('client.exe'))), \
             patch('scripts.window.get_window_info', return_value={'width': 1920, 'height': 1080}), \
             patch.object(desktop, 'check_game_size'), \
             patch.object(game, 'enter_game_by_tab_prompt', side_effect=[disconnected, disconnected]), \
             patch.object(game, 'click_text_by_ocr', return_value={'clicked': True}) as click, \
             patch.object(desktop.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '重连后仍然断开'):
                desktop.ensure_game()
        self.assertEqual(click.call_count, 1)

    def test_loading_black_frame_waits_without_navigation_or_relaunch(self):
        from scripts.screenshot import ScreenshotNotReadyError
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(desktop, "check_game_size"), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[ScreenshotNotReadyError("black"), {"success": True}]), \
             patch.object(game, "click_text_by_ocr") as click, \
             patch.object(desktop.subprocess, "Popen") as start, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
        click.assert_not_called()
        start.assert_not_called()

    def test_obscured_launcher_activates_before_capture(self):
        with patch.object(launcher.win32gui, "IsIconic", return_value=False), \
             patch.object(launcher.win32gui, "GetForegroundWindow", side_effect=[2, 1]), \
             patch.object(launcher.win32gui, "SetForegroundWindow") as focus, \
             patch("scripts.keyboard.press_key") as key, \
             patch.object(launcher.time, "sleep"):
            self.assertTrue(launcher._activate_hwnd(1))
        key.assert_called_once_with("alt", delay_ms=30)
        focus.assert_called_once_with(1)

    def test_task_view_overlay_is_dismissed_before_activating_launcher(self):
        with patch.object(launcher.win32gui, "IsIconic", return_value=False), \
             patch.object(launcher.win32gui, "GetForegroundWindow", side_effect=[99, 1]), \
             patch.object(launcher.win32gui, "GetClassName", return_value="XamlExplorerHostIslandWindow"), \
             patch.object(launcher.win32gui, "GetWindowText", return_value="任务视图"), \
             patch.object(launcher.win32gui, "SetForegroundWindow") as focus, \
             patch("scripts.keyboard.press_key") as key, \
             patch.object(launcher.time, "sleep"):
            self.assertTrue(launcher._activate_hwnd(1))
        self.assertEqual(key.call_args_list, [call("esc", delay_ms=30), call("alt", delay_ms=30)])
        focus.assert_called_once_with(1)

    def test_failed_activation_does_not_capture_another_app(self):
        with patch.object(launcher, "_activate_hwnd", return_value=False), \
             patch.object(launcher, "capture_screen_rect") as capture:
            with self.assertRaisesRegex(RuntimeError, "前台"):
                launcher._capture_hwnd(1)
        capture.assert_not_called()

    def test_stale_launcher_hwnd_returns_none_while_other_winerrors_raise(self):
        import pywintypes
        for code in (6, 1400):
            with self.subTest(winerror=code), \
                 patch.object(launcher, "_activate_hwnd",
                              side_effect=pywintypes.error(code, "SetForegroundWindow", "invalid handle")), \
                 patch.object(launcher, "capture_screen_rect") as capture:
                self.assertEqual(launcher._capture_hwnd(1), (None, None))
                capture.assert_not_called()
        with patch.object(launcher, "_activate_hwnd",
                          side_effect=pywintypes.error(5, "SetForegroundWindow", "access denied")):
            with self.assertRaises(pywintypes.error):
                launcher._capture_hwnd(1)

    def setUp(self):
        permit = patch('scripts.device_activity.require_permission')
        permit.start()
        self.addCleanup(permit.stop)
        self.options = {
            **desktop.DEFAULTS,
            "launcher_path": "launcher.exe",
            "game_root": "game",
            "width": 2560,
            "height": 1600,
        }
        windows = patch.object(launcher, "_visible_windows", return_value=[])
        windows.start()
        self.addCleanup(windows.stop)
        activation = patch("scripts.window.activate_window", return_value=True)
        activation.start()
        self.addCleanup(activation.stop)

    def test_defaults_and_detect_game_paths(self):
        import json
        self.assertEqual((desktop.DEFAULTS["width"], desktop.DEFAULTS["height"]), (1920, 1080))
        example = json.loads((Path(__file__).resolve().parent.parent / "config.production.example.json").read_text(encoding="utf-8"))
        self.assertTrue(example["desktop"]["auto_start"])
        self.assertEqual((example["desktop"]["width"], example["desktop"]["height"]), (1920, 1080))
        self.assertEqual(example["automation"]["idle_minutes"], 1)
        self.assertEqual(example["market_production"]["station_levels"],
                         {"tech_center": 3, "workbench": 3, "pharmacy_station": 3, "armor_bench": 3})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            launcher_exe = root / "Delta Force" / "launcher" / "delta_force_launcher.exe"
            launcher_exe.parent.mkdir(parents=True)
            launcher_exe.touch()
            client_exe = root / "Delta Force" / "Delta Force" / "DeltaForce" / "Binaries" / "Win64" / "DeltaForceClient-Win64-Shipping.exe"
            client_exe.parent.mkdir(parents=True)
            client_exe.touch()
            fake_proc = Mock(info={"name": "delta_force_launcher.exe", "exe": str(launcher_exe)})
            with patch("psutil.process_iter", return_value=[fake_proc]):
                detected = desktop.detect_game_paths()
            self.assertEqual(detected["launcher_path"], str(launcher_exe))
            self.assertEqual(detected["game_root"], str(root / "Delta Force" / "Delta Force"))

    def test_install_can_live_in_directory_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="delta portable ") as folder:
            root = Path(folder)
            exe = root / "official launcher.exe"
            exe.touch()
            client = root / "DeltaForce/Binaries/Win64/DeltaForceClient-Win64-Shipping.exe"
            client.parent.mkdir(parents=True)
            client.touch()
            actual = desktop.validate_paths({**self.options, "launcher_path": str(exe), "game_root": str(root)})
            self.assertEqual(actual, (exe, client))

    def test_rejects_wrong_game_root(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "launcher.exe"
            exe.touch()
            with self.assertRaisesRegex(ValueError, "游戏目录"):
                desktop.validate_paths({**self.options, "launcher_path": str(exe), "game_root": folder})

    def test_existing_game_is_not_relaunched(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", return_value={"success": True}), \
             patch.object(desktop.subprocess, "Popen") as start:
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
            start.assert_not_called()

    def test_mode_selection_is_followed_by_lobby_verification(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]}, {"success": True}]), \
             patch.object(game, "click_text_by_ocr", return_value={"clicked": True}) as click, \
             patch.object(desktop, "check_game_size") as size_check, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
            click.assert_called_once_with("前往游玩", capture_after=False)
            self.assertEqual(size_check.call_count, 2)

    def test_cold_launch_clicks_once_and_waits_for_verified_lobby(self):
        game_window = {"width": 2560, "height": 1600}
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", side_effect=[None, None, None, game_window, game_window]), \
             patch.object(launcher, "_find_visible_window_by_process_name", side_effect=[None, 1]), \
             patch.object(launcher, "_capture_hwnd", return_value=(Mock(size=(1400, 720)), None)), \
             patch("scripts.rapidocr_reader.read_rapidocr_items", return_value={"items": [
                 {"text": "开始游戏", "box": {"x": 1180, "y": 630}}]}), \
             patch.object(launcher, "_click_hwnd_client", return_value=True) as click, \
             patch.object(game, "enter_game_by_tab_prompt", return_value={"success": True}) as enter, \
             patch.object(desktop.subprocess, "Popen") as start, \
             patch.object(desktop.time, "sleep"):
            result = desktop.ensure_game()
        start.assert_called_once_with(["launcher.exe"], cwd=".")
        click.assert_called_once_with(1, 1180, 630)
        enter.assert_called_once()
        self.assertEqual({key: result[key] for key in ('success', 'launched', 'enteredLobby')},
                         {"success": True, "launched": True, "enteredLobby": True})

    def test_mode_button_disappearing_during_transition_is_reobserved(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]},
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]}, {"success": True}]), \
             patch.object(game, "click_text_by_ocr", side_effect=[
                 {"clicked": False, "found": False}, {"clicked": True}]) as click, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
        self.assertEqual(click.call_count, 2)

    def test_resolution_mismatch_stops(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch("scripts.window.get_window_info", return_value={"hwnd": 1, "width": 1920, "height": 1080}), \
             patch("win32gui.GetWindowLong", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "客户区"):
                desktop.check_game_size()

    def test_windowed_startup_restores_configured_client_size_with_borders(self):
        import win32con
        options = {**self.options, "width": 1920, "height": 1080}
        with patch.object(desktop, "settings", return_value=options), \
             patch("scripts.window.get_window_info", side_effect=[
                 {"hwnd": 1, "width": 1400, "height": 630},
                 {"hwnd": 1, "width": 1920, "height": 1080}]), \
             patch("win32gui.GetWindowLong", return_value=win32con.WS_CAPTION), \
             patch("win32gui.GetWindowRect", return_value=(692, 260, 2108, 929)), \
             patch("win32api.MonitorFromWindow", return_value=1), \
             patch("win32api.GetMonitorInfo", return_value={"Work": (0, 0, 2800, 1220)}), \
             patch("win32gui.SetWindowPos") as resize, patch.object(desktop.time, "sleep"):
            self.assertEqual(desktop.check_game_size()["width"], 1920)
        resize.assert_called_once_with(1, 0, 432, 50, 1936, 1119,
                                       win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

    def test_login_prompt_does_not_click_anything(self):
        for prompt_texts in (["扫码登录"], ["密码登录", "请输入QQ账号", "请输入QQ密码"]):
            with self.subTest(prompt_texts=prompt_texts), \
                 patch.object(desktop, "settings", return_value=self.options), \
                 patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
                 patch("scripts.window.get_window_info", return_value=None), \
                 patch.object(launcher, "_find_visible_window_by_process_name", return_value=1), \
                 patch.object(launcher, "_capture_hwnd", return_value=(Mock(size=(1400, 720)), None)), \
                 patch("scripts.rapidocr_reader.read_rapidocr_items",
                       return_value={"items": [{"text": t} for t in prompt_texts]}), \
                 patch.object(launcher, "_click_hwnd_client") as click:
                with self.assertRaisesRegex(RuntimeError, "需要登录"):
                    desktop.ensure_game()
                click.assert_not_called()

    def test_launcher_stuck_running_without_game_client_fails_fast(self):
        now = [0.0]

        def advance(_seconds):
            now[0] += 10.0

        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value=None), \
             patch.object(launcher, "_find_visible_window_by_process_name", return_value=1), \
             patch.object(launcher, "_capture_hwnd", return_value=(Mock(size=(1400, 720)), None)), \
             patch("scripts.rapidocr_reader.read_rapidocr_items",
                   return_value={"items": [{"text": "游戏运行中"}]}), \
             patch("psutil.process_iter", return_value=[]), \
             patch.object(desktop.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(desktop.time, "sleep", side_effect=advance):
            with self.assertRaisesRegex(RuntimeError, "游戏运行中"):
                desktop.ensure_game()
            self.assertLess(now[0], 60.0)

    def test_security_prompt_stops_before_game_input(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(launcher, "_visible_windows", return_value=[{"title": "安全功能提示"}]), \
             patch.object(game, "enter_game_by_tab_prompt") as enter:
            with self.assertRaisesRegex(RuntimeError, "安全功能提示"):
                desktop.ensure_game()
            enter.assert_not_called()


def mode_word(text, x, y):
    return {'text': text, 'box': {'x': x, 'y': y, 'width': 100, 'height': 25}, 'score': 1}


class ModeSelectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = Image.new('RGB', (1920, 1080))
        self.now = 0.0
        self.click_times = []
        self.enterContext(patch.object(desktop, '__file__', str(self.root / 'scripts/desktop_runtime.py')))
        self.enterContext(patch.object(desktop, 'settings', return_value={**desktop.DEFAULTS, 'wait_seconds': 90}))
        self.enterContext(patch.object(desktop, 'validate_paths', return_value=(Path('launcher.exe'), Path('client.exe'))))
        self.enterContext(patch.object(desktop, 'assert_input_allowed'))
        self.enterContext(patch.object(desktop, 'check_game_size'))
        self.enterContext(patch('scripts.window.get_window_info', return_value={'width': 1920, 'height': 1080}))
        self.enterContext(patch('scripts.window.activate_window', return_value=True))
        self.enterContext(patch.object(launcher, '_visible_windows', return_value=[]))
        self.enterContext(patch.object(game, 'take_screenshot', return_value='mode.png'))
        self.enterContext(patch.object(game, '_load_screenshot', return_value=self.image))
        self.ocr = self.enterContext(patch.object(game, 'read_rapidocr_items'))
        self.focus = self.enterContext(patch.object(game, 'activate_window', return_value=True))
        self.keys = self.enterContext(patch.object(game, 'press_key', return_value=True))
        self.clicks = self.enterContext(patch.object(game, 'click',
            side_effect=lambda *args, **kwargs: self.click_times.append(self.now) or True))
        self.text_clicks = self.enterContext(patch.object(game, 'click_text_by_ocr', return_value={'clicked': True}))
        self.enterContext(patch.object(desktop.time, 'monotonic', side_effect=lambda: self.now))
        self.enterContext(patch.object(desktop.time, 'sleep', side_effect=self.advance))

    def advance(self, seconds):
        self.now += seconds

    def items(self, hero='全面战场', play_x=720, card=True, play_text='前往游玩'):
        items = [mode_word('常驻', 200, 60), mode_word('精选', 400, 60), mode_word('选择', 100, 1040),
                 mode_word('全面战场', 760, 990), mode_word('黑潮爆破', 1250, 990)]
        if hero:
            items.append(mode_word(hero, 150, 230))
        if play_x is not None:
            items.append(mode_word(play_text, play_x, 981))
        if card:
            items.append(mode_word('烽火地带', 216, 990))
        return items

    def test_mode_select_inspection_switches_each_non_fenghuo_hero(self):
        for hero in ('全面战场', '黑潮爆破', '红鼠窝竞技场', '黑鹰坠落'):
            with self.subTest(hero=hero):
                self.assertEqual(game.inspect_mode_select(self.items(hero, play_x=186), self.image.size),
                                 {'state': 'switch_card', 'click': (216, 946)})

    def test_mode_select_inspection_requires_fenghuo_hero_or_left_play_button(self):
        for hero, play_x, expected in (('烽火地带', 720, 'ready_to_play'),
                                       (None, 186, 'ready_to_play'), (None, 720, 'switch_card')):
            with self.subTest(hero=hero, play_x=play_x):
                result = game.inspect_mode_select(self.items(hero, play_x), self.image.size)
                self.assertEqual(result, {'state': expected, 'click': (play_x, 981) if expected == 'ready_to_play' else (216, 946)})

    def test_mode_select_inspection_accepts_play_arrow_suffixes(self):
        for play_text in ('前往游玩 >>', '前往游玩>', '前往游玩»'):
            for hero, play_x, expected in (('烽火地带', 186, 'ready_to_play'),
                                           ('烽火地带', 720, 'ready_to_play'),
                                           ('全面战场', 186, 'switch_card')):
                with self.subTest(play_text=play_text, hero=hero, play_x=play_x):
                    items = self.items(hero, play_x, play_text=play_text)
                    self.assertEqual(game.inspect_mode_select(items, self.image.size),
                                     {'state': expected, 'click': (play_x, 981) if expected == 'ready_to_play' else (216, 946)})

    def test_mode_select_runtime_plays_selected_card_with_arrow_suffixes(self):
        lobby = [mode_word('仓库', 300, 60), mode_word('特勤处', 900, 60)]
        for play_text in ('前往游玩 >>', '前往游玩>', '前往游玩»'):
            with self.subTest(play_text=play_text):
                self.ocr.side_effect = [{'items': self.items('烽火地带', 186, play_text=play_text)},
                                        {'items': lobby}]
                self.clicks.reset_mock()
                self.assertTrue(desktop.ensure_game()['enteredLobby'])
                self.clicks.assert_called_once_with(186, 981, game.WINDOW_TITLE, background=False)
                self.text_clicks.assert_not_called()
                self.keys.assert_not_called()

    def test_mode_select_runtime_switches_card_with_play_arrow_suffix(self):
        lobby = [mode_word('仓库', 300, 60), mode_word('特勤处', 900, 60)]
        self.ocr.side_effect = [{'items': self.items('全面战场', play_text='前往游玩 >>')},
                                {'items': self.items('烽火地带', 186)}, {'items': lobby}]
        self.assertTrue(desktop.ensure_game()['enteredLobby'])
        self.assertEqual(self.clicks.call_args_list, [
            call(216, 946, game.WINDOW_TITLE, background=False),
            call(186, 981, game.WINDOW_TITLE, background=False)])
        self.text_clicks.assert_not_called()
        self.keys.assert_not_called()

    def test_mode_select_inspection_transitions_without_evidence_and_rejects_other_pages(self):
        for items in (self.items(card=False), self.items(hero=None, play_x=None, card=False)):
            with self.subTest(items=items):
                self.assertEqual(game.inspect_mode_select(items, self.image.size), {'state': 'transitioning'})
        self.assertIsNone(game.inspect_mode_select([mode_word('活动公告', 150, 230), mode_word('关闭', 979, 916)], self.image.size))
        self.assertEqual(game.inspect_mode_select(self.items(play_x=None), self.image.size),
                         {'state': 'switch_card', 'click': (216, 946)})

    def test_mode_select_inspection_respects_bands_and_prefers_leftmost_card(self):
        items = [mode_word('烽火地带', 1100, 1000), *self.items()]
        self.assertEqual(game.inspect_mode_select(items, self.image.size), {'state': 'switch_card', 'click': (216, 946)})
        items = self.items(hero=None, play_x=186)
        items += [mode_word('全面战场', 150, 100), mode_word('黑潮爆破', 1200, 230)]
        self.assertEqual(game.inspect_mode_select(items, self.image.size), {'state': 'ready_to_play', 'click': (186, 981)})
        items = self.items(hero=None, play_x=None, card=False)
        items += [mode_word('前往游玩', 186, 700), mode_word('烽火地带', 216, 700)]
        self.assertEqual(game.inspect_mode_select(items, self.image.size), {'state': 'transitioning'})

    def test_mode_select_entry_exposes_positioned_evidence_size_and_veto(self):
        items = self.items()
        self.ocr.return_value = {'items': items}
        result = game.enter_game_by_tab_prompt()
        self.assertFalse(result['success'])
        self.assertEqual(result['ocrItems'], items)
        self.assertEqual(result['imageSize'], [1920, 1080])
        self.assertEqual(result['veto'], 'mode_select')
        self.keys.assert_not_called()
        self.clicks.assert_not_called()

    def test_mode_select_unsuccessful_entry_always_preserves_initial_frame_evidence(self):
        cases = [([mode_word('安全功能提示', 100, 200)], True),
                 ([mode_word('离开特勤处', 100, 200), mode_word('退出游戏', 100, 300)], True),
                 ([mode_word('离开特勤处', 100, 200), mode_word('退出游戏', 100, 300)], False),
                 ([mode_word('关闭', 979, 916)], True), ([mode_word('关闭', 979, 916)], False),
                 ([mode_word('加载中', 100, 200)], True),
                 ([mode_word('Tab', 960, 1000), mode_word('开始游戏', 960, 1020)], True),
                 ([mode_word('Tab', 960, 1000), mode_word('开始游戏', 960, 1020)], False)]
        for items, activated in cases:
            with self.subTest(items=items, activated=activated):
                self.ocr.return_value = {'items': items}
                self.focus.return_value = activated
                result = game.enter_game_by_tab_prompt()
                self.assertFalse(result['success'])
                self.assertEqual(result['ocrItems'], items)
                self.assertEqual(result['imageSize'], [1920, 1080])

    def test_mode_select_runtime_switches_card_before_play_then_verifies_lobby(self):
        lobby = [mode_word('仓库', 300, 60), mode_word('特勤处', 900, 60)]
        for hero in ('全面战场', '黑潮爆破'):
            with self.subTest(hero=hero):
                self.ocr.side_effect = [{'items': self.items(hero)},
                    {'items': self.items('烽火地带', 186)}, {'items': lobby}]
                self.clicks.reset_mock()
                self.text_clicks.reset_mock()
                self.assertTrue(desktop.ensure_game()['enteredLobby'])
                self.assertEqual(self.clicks.call_args_list, [
                    call(216, 946, game.WINDOW_TITLE, background=False),
                    call(186, 981, game.WINDOW_TITLE, background=False)])
                self.text_clicks.assert_not_called()
                self.keys.assert_not_called()

    def test_mode_select_card_stall_stops_after_three_switches_and_saves_diagnostic(self):
        self.ocr.return_value = {'items': self.items()}
        with self.assertRaisesRegex(RuntimeError, '模式选择未能进入烽火地带大厅，已停止重复点击'):
            desktop.ensure_game()
        self.assertEqual(self.clicks.call_args_list, [call(216, 946, game.WINDOW_TITLE, background=False)] * 3)
        self.assertEqual(len(list(self.root.rglob('mode_select_stalled.png'))), 1)
        self.text_clicks.assert_not_called()

    def test_mode_select_play_stall_retries_after_ten_seconds_then_stops_after_fifteen(self):
        self.ocr.return_value = {'items': self.items('烽火地带', 186)}
        with self.assertRaisesRegex(RuntimeError, '模式选择未能进入烽火地带大厅，已停止重复点击'):
            desktop.ensure_game()
        self.assertEqual(self.clicks.call_args_list, [call(186, 981, game.WINDOW_TITLE, background=False)] * 2)
        self.assertGreaterEqual(self.click_times[1] - self.click_times[0], 10)
        self.assertGreaterEqual(self.now - self.click_times[1], 15)
        self.assertLess(self.now, 35)
        self.assertEqual(len(list(self.root.rglob('mode_select_stalled.png'))), 1)
        self.text_clicks.assert_not_called()

    def test_mode_select_transitioning_reobserves_without_text_fallback(self):
        transitioning = self.items(card=False) + [mode_word('烽火地带', 216, 700)]
        lobby = [mode_word('仓库', 300, 60), mode_word('特勤处', 900, 60)]
        self.ocr.side_effect = [{'items': transitioning}, {'items': self.items('烽火地带', 186)}, {'items': lobby}]
        self.assertTrue(desktop.ensure_game()['enteredLobby'])
        self.clicks.assert_called_once_with(186, 981, game.WINDOW_TITLE, background=False)
        self.text_clicks.assert_not_called()

    def test_mode_select_failed_card_or_play_click_stops_with_clear_error(self):
        self.clicks.side_effect = None
        self.clicks.return_value = False
        for hero, message in (('全面战场', '无法切换至烽火地带模式'), ('烽火地带', '无法进入烽火地带模式')):
            with self.subTest(hero=hero):
                self.ocr.return_value = {'items': self.items(hero, 186)}
                self.clicks.reset_mock()
                with self.assertRaisesRegex(RuntimeError, message):
                    desktop.ensure_game()
                self.clicks.assert_called_once()


if __name__ == "__main__":
    unittest.main()
