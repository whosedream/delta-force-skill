from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import production
from scripts import desktop_runtime as desktop
from scripts.games import delta_force as game


def word(text, x=960, y=400):
    return {'text': text, 'box': {'x': x, 'y': y, 'width': 100, 'height': 25}, 'score': 1}


class GenericPopupTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new('RGB', (1920, 1080))

    def enter(self, items):
        with patch.multiple(game, take_screenshot=Mock(return_value='popup.png'),
            _load_screenshot=Mock(return_value=self.image),
            read_rapidocr_items=Mock(side_effect=lambda image: {'items': items if image.size == self.image.size else []}),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(return_value=True)), \
             patch.object(game.time, 'sleep'):
            result = game.enter_game_by_tab_prompt()
            return result, game.press_key, game.click

    def test_tier_one_unseen_title_footer_prompts_use_space(self):
        for label in ('继续', '跳过', '关闭', '空格继续', 'SPACE 继续', '点击继续', '按空格继续', '按任意键继续'):
            with self.subTest(label=label):
                result, keys, clicks = self.enter([word('从未见过的活动海报'), word('前往领取', 1500, 700), word(label, 960, 1040)])
                self.assertEqual(result['reason'], 'intro_skipped' if label == '跳过' else 'promotion_dismissed')
                self.assertTrue(result['pressed'])
                keys.assert_called_once_with('space')
                clicks.assert_not_called()

    def test_tier_one_announcement_with_raid_words_still_uses_space(self):
        for title in ('仓库更新公告', '安全箱更新公告', '周末双倍撤离奖励公告'):
            with self.subTest(title=title):
                result, keys, clicks = self.enter([word(title), word('继续', 960, 1040)])
                self.assertEqual(result['reason'], 'promotion_dismissed')
                keys.assert_called_once_with('space')
                clicks.assert_not_called()

    def test_tier_two_bottom_left_escape_does_not_click(self):
        for label in ('Esc 关闭', 'eSc 跳过'):
            with self.subTest(label=label):
                result, keys, clicks = self.enter([word('任意新活动'), word(label, 100, 1040)])
                self.assertEqual(result['reason'], 'popup_escaped')
                keys.assert_called_once_with('esc')
                clicks.assert_not_called()

    def test_tier_two_return_footer_is_unknown_and_never_sends_input(self):
        for body in ([], [word('任意新活动')]):
            with self.subTest(body=body):
                items = [*body, word('Esc 返回', 100, 1040)]
                _, keys, clicks = self.enter(items)
                keys.assert_not_called()

    def test_optional_anticheat_preboot_trial_modal_clicks_cancel_without_clicking_install(self):
        modal = [
            word('安装反作弊预启动模式', 684, 295),
            word('目前处于试运营阶段，诚邀您提前安装', 937, 466),
            word('取消', 801, 702),
            word('安装', 1119, 702),
            word('Esc', 935, 943),
            word('返回', 972, 942),
        ]
        for extra in ([], [word('进入特勤处', 200, 840), word('客服', 200, 900), word('设置', 200, 950), word('退出游戏', 200, 1000)]):
            with self.subTest(drawer=bool(extra)):
                frame = modal + extra
                result, keys, clicks = self.enter(frame)
                self.assertEqual(result['reason'], 'popup_closed')
                clicks.assert_called_once_with(801, 702, game.WINDOW_TITLE, background=False)
                keys.assert_not_called()
                self.assertEqual(game.classify_navigation_screen(self.image, frame), 'pre_lobby')

    def test_lobby_side_drawer_dismisses_with_escape(self):
        drawer = [word('进入特勤处', 200, 840), word('客服', 200, 900), word('设置', 200, 950), word('退出游戏', 200, 1000)]
        result, keys, clicks = self.enter(drawer)
        self.assertEqual(result['reason'], 'base_pause_dismissed')
        keys.assert_called_once_with('esc')
        clicks.assert_not_called()
        self.assertEqual(game.classify_navigation_screen(self.image, drawer), 'pre_lobby')

    def test_anticheat_modal_without_trial_or_cancel_or_with_security_veto_never_sends_input(self):
        base = [
            word('安装反作弊预启动模式', 684, 295),
            word('目前处于试运营阶段，诚邀您提前安装', 937, 466),
            word('取消', 801, 702),
            word('安装', 1119, 702),
            word('Esc', 935, 943),
            word('返回', 972, 942),
        ]
        cases = [
            [w for w in base if '试运营阶段' not in w['text']],
            [w for w in base if w['text'] != '取消'],
            base + [word('安全功能提示', 960, 200)],
        ]
        for items in cases:
            with self.subTest(texts=[w['text'] for w in items]):
                _, keys, clicks = self.enter(items)
                keys.assert_not_called()
                clicks.assert_not_called()
                clicks.assert_not_called()
                self.assertEqual(game.classify_navigation_screen(self.image, items), 'unknown')

    def test_tier_two_map_backpack_and_raid_markers_veto_escape_with_zero_inputs(self):
        scenes = [('战术地图', '撤离点', 'Esc 返回'), ('地图', 'Esc 返回'),
                  ('安全箱', '负重', 'Esc 返回'), ('背包', 'Esc 关闭')]
        scenes += [(marker, footer) for marker in ('地图', '撤离点', '标记', '距离', '任务追踪', '局内背包',
                   '装备价值', '胸挂', '安全箱', '口袋', '负重', '仓库')
                   for footer in ('Esc 关闭', 'Esc 跳过')]
        for *body, footer in scenes:
            with self.subTest(body=body, footer=footer):
                items = [*[word(text) for text in body], word(footer, 100, 1040)]
                _, keys, clicks = self.enter(items)
                keys.assert_not_called()
                clicks.assert_not_called()
                self.assertEqual(game.classify_navigation_screen(self.image, items), 'unknown')

    def test_tier_two_split_escape_footer_with_stash_markers_never_clicks_label(self):
        for label in ('关闭', '跳过'):
            with self.subTest(label=label):
                items = [word('安全'), word('箱'), word('负 重'),
                         word('Esc', 40, 1040), word(label, 120, 1040)]
                _, keys, clicks = self.enter(items)
                keys.assert_not_called()
                clicks.assert_not_called()
                self.assertEqual(game.classify_navigation_screen(self.image, items), 'unknown')

    def test_tier_two_task_announcement_with_split_escape_footer_still_escapes(self):
        for label in ('关闭', '跳过'):
            with self.subTest(label=label):
                items = [word('任务更新公告'), word('Esc', 40, 1040), word(label, 120, 1040)]
                result, keys, clicks = self.enter(items)
                self.assertEqual(result['reason'], 'popup_escaped')
                keys.assert_called_once_with('esc')
                clicks.assert_not_called()
                self.assertEqual(game.classify_navigation_screen(self.image, items), 'pre_lobby')

    def test_tier_two_run_round_refuses_map_and_backpack_without_startup_or_inputs(self):
        scenes = [('战术地图', '撤离点', 'Esc 返回'), ('地图', 'Esc 返回'),
                  ('安全箱', '负重', 'Esc 返回'), ('背包', 'Esc 关闭'),
                  ('安全箱', '负重', '关闭'), ('安全箱', '负重', '跳过'), ('战术地图', '撤离点', '关闭')]
        for *body, footer in scenes:
            with self.subTest(body=body, footer=footer), tempfile.TemporaryDirectory() as folder, \
                 patch.object(production, 'ROOT', Path(folder)), patch.object(production, 'load_config', return_value={}), \
                 patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
                 patch.object(desktop, 'ensure_game', return_value={}) as startup, \
                 patch.multiple(game, take_screenshot=Mock(return_value='popup.png'),
                     _load_screenshot=Mock(return_value=self.image),
                     read_rapidocr_items=Mock(return_value={'items': [*[word(text) for text in body], word(footer, 100, 1040)]}),
                     check_teqinchu_overview=Mock(return_value={'success': False, 'screenshotPath': 'popup.png'}),
                     press_key=Mock(), click=Mock()):
                with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
                    production.run_round({'selected': []})
                startup.assert_not_called()
                game.press_key.assert_not_called()
                game.click.assert_not_called()
                safe = game.ensure_manufacturing()
                self.assertFalse(safe['safe'])
                self.assertEqual(safe['reason'], 'unsafe_not_in_lobby')
                self.assertEqual(safe['steps'][-1]['screen'], 'unknown')

    def test_tier_three_missing_esc_raid_markers_keep_unknown_without_inputs(self):
        for body in (('安全箱', '负重'), ('安全', '箱', '负 重'), ('战术地图', '撤离点')):
            for label in ('关闭', '跳过'):
                items = [*[word(text) for text in body], word(label, 120, 1040)]
                _, keys, clicks = self.enter(items)
                with self.subTest(body=body, label=label, contract='classification'):
                    self.assertEqual(game.classify_navigation_screen(self.image, items), 'unknown')
                with self.subTest(body=body, label=label, contract='dismissal'):
                    self.assertIsNone(game._detect_structural_popup_dismiss(self.image, items))
                with self.subTest(body=body, label=label, contract='inputs'):
                    keys.assert_not_called()
                    clicks.assert_not_called()

    def test_tier_three_unique_neutral_close_button_is_clicked(self):
        for label in ('关闭', '我知道了', '暂不', '[×关闭X]', '以后再说', '关闭弹窗'):
            with self.subTest(label=label):
                result, keys, clicks = self.enter([word('新活动'), word('前往领取', 1400, 700), word(label, 1200, 800)])
                self.assertEqual(result['reason'], 'popup_closed')
                keys.assert_not_called()
                clicks.assert_called_once_with(1200, 800, game.WINDOW_TITLE, background=False)

    def test_blacklisted_ambiguous_or_body_labels_never_click(self):
        examples = [[word(label, 1200, 800)] for label in
                    ('确定', '确认', '前往领取', '购买', '上架', '暂不前往', '暂不参与', '点击这里关闭', '×')]
        examples += [[word('关闭', 1000, 700), word('关闭', 1200, 800)], [word('继续', 300, 500)]]
        for items in examples:
            with self.subTest(items=items):
                self.assertIsNone(game._detect_structural_popup_dismiss(self.image, items))
                _, keys, clicks = self.enter(items)
                keys.assert_not_called()
                clicks.assert_not_called()

    def test_all_transaction_system_and_combat_markers_veto_every_tier(self):
        vetoes = ('退出战局', '放弃行动', '继续游戏', '撤离倒计时', '战局结算', '购买', '上架', '确认支付',
                  '价格变化', '使用售位', '在售最低价', '缺料补齐', '补齐材料', '交易记录', '离开特勤处',
                  '退出游戏', '扫码登录', '二维码登录', '请输入密码', '安全功能提示', '与三角洲行动网络断开')
        for marker in vetoes:
            for prompt in (word('继续', 960, 1040), word('Esc 关闭', 100, 1040), word('关闭', 1200, 800)):
                with self.subTest(marker=marker, prompt=prompt):
                    items = [word('未知活动'), word(marker), prompt]
                    self.assertIsNone(game._detect_structural_popup_dismiss(self.image, items))
                    _, keys, clicks = self.enter(items)
                    keys.assert_not_called()
                    clicks.assert_not_called()

    def test_verified_navigation_pages_veto_generic_dismissal(self):
        pages = [[word('仓库', 300, 60), word('特勤处', 900, 60)],
                 [word('技术中心', 230, 260), word('工作台', 583, 260)],
                 [word('烽火地带'), word('前往游玩', 200, 985)],
                 [word('常驻', 200, 55), word('精选', 400, 55), word('选择', 100, 1040)],
                 [word('常驻', 200, 140), word('精选', 400, 140), word('选择', 100, 1040)],
                 [word('游戏', 200, 80), word('视频', 800, 80), word('Esc 返回', 100, 1040)],
                 [word('Tab', 960, 1000), word('开始游戏', 960, 1020)]]
        for page in pages:
            with self.subTest(page=page):
                self.assertIsNone(game._detect_structural_popup_dismiss(self.image, [*page, word('继续', 960, 1040)]))

    def test_dismissal_tier_priority_is_space_then_escape_then_click(self):
        items = [word('新活动'), word('继续', 960, 1040), word('Esc 关闭', 100, 1040), word('我知道了', 1200, 800)]
        self.assertEqual(game._detect_structural_popup_dismiss(self.image, items)['action'], 'space')
        self.assertEqual(game._detect_structural_popup_dismiss(self.image, items[0:1] + items[2:])['action'], 'esc')

    def test_generic_escape_and_close_are_pre_lobby_and_continue_verified_recovery(self):
        for prompt, reason in ((word('Esc 关闭', 100, 1040), 'popup_escaped'), (word('我知道了', 1200, 800), 'popup_closed')):
            with self.subTest(reason=reason):
                self.assertEqual(game.classify_navigation_screen(self.image, [word('未知活动'), prompt]), 'pre_lobby')
                with patch.multiple(game, check_teqinchu_overview=Mock(side_effect=[{'success': False}, {'success': True}]),
                    check_teqinchu_idle_slot=Mock(return_value={'success': False}),
                    enter_game_by_tab_prompt=Mock(side_effect=[{'success': False, 'reason': reason}, {'success': True}]),
                    detect_text_by_ocr=Mock(return_value={'found': True, 'bestMatch': {'matchType': 'exact'}}),
                    click_text_by_ocr=Mock(return_value={'clicked': True})), patch.object(game.time, 'sleep'):
                    self.assertTrue(game.check_game_safe_for_automation()['safe'])
                    self.assertEqual(game.enter_game_by_tab_prompt.call_count, 2)


class PopupStallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = Image.new('RGB', (1920, 1080))
        self.frames = [['新海报', '活动详情', '继续']]
        self.frame_index = 0
        self.tick = 0
        self.enterContext(patch.object(desktop, '__file__', str(self.root / 'scripts/desktop_runtime.py')))
        self.enterContext(patch.object(desktop, 'settings', return_value={'wait_seconds': 120}))
        self.enterContext(patch.object(desktop, 'validate_paths', return_value=(Path('launcher.exe'), Path('game.exe'))))
        self.enterContext(patch.object(desktop, 'assert_input_allowed'))
        self.enterContext(patch('scripts.window.get_window_info', return_value={'hwnd': 1}))
        self.enterContext(patch('scripts.window.activate_window', return_value=True))
        self.enterContext(patch.object(game, 'activate_window', return_value=True))
        self.enterContext(patch('scripts.games.wegame_delta_force._visible_windows', return_value=[]))
        self.enterContext(patch.object(desktop, 'check_game_size'))
        self.enterContext(patch.object(game, 'take_screenshot', return_value='popup.png'))
        self.enterContext(patch.object(game, '_load_screenshot', return_value=self.image))
        self.enterContext(patch.object(game, '_ocr_texts', side_effect=self.texts))
        self.keys = self.enterContext(patch.object(game, 'press_key', return_value=True))
        self.enterContext(patch.object(game, 'click', return_value=True))
        self.enterContext(patch.object(desktop.time, 'sleep'))
        self.enterContext(patch.object(desktop.time, 'monotonic', side_effect=self.clock))

    def texts(self, image, **kwargs):
        if image.size != self.image.size:
            return ['继续']
        result = self.frames[min(self.frame_index, len(self.frames) - 1)]
        self.frame_index += 1
        return result

    def clock(self):
        self.tick += 1
        return self.tick

    def test_same_normalized_stuck_popup_stops_before_third_input_and_saves_image(self):
        self.frames = [['  新海报 ', '活动详情', '继续'], ['继续', '活动详情', '新海报']]
        with self.assertRaisesRegex(RuntimeError, '启动/活动弹窗连续尝试后未关闭，停止重复操作以防误触'):
            desktop.ensure_game()
        self.assertEqual(self.keys.call_count, 2)
        self.assertEqual(len(list(self.root.rglob('*.png'))), 1)

    def test_ninth_distinct_popup_is_blocked_before_input(self):
        self.frames = [[f'新海报{i}', '活动详情', '继续'] for i in range(9)]
        with self.assertRaisesRegex(RuntimeError, '启动/活动弹窗连续尝试后未关闭，停止重复操作以防误触'):
            desktop.ensure_game()
        self.assertEqual(self.keys.call_count, 8)
        self.assertEqual(len(list(self.root.rglob('*.png'))), 1)

    def test_changed_popup_resets_consecutive_attempts_and_lobby_still_verifies(self):
        self.frames = [['新海报A', '详情', '继续'], ['新海报B', '详情', '继续'],
                       ['新海报A', '详情', '继续'], ['特勤处', '交易行']]
        self.assertTrue(desktop.ensure_game()['enteredLobby'])
        self.assertEqual(self.keys.call_count, 3)

    def test_new_dismissal_reasons_use_fast_reobservation(self):
        for reason in ('popup_escaped', 'popup_closed'):
            with self.subTest(reason=reason), patch.object(game, 'enter_game_by_tab_prompt', side_effect=[
                {'success': False, 'reason': reason, 'ocrTexts': ['新海报']}, {'success': True}]), \
                 patch.object(desktop.time, 'sleep') as sleep:
                self.assertTrue(desktop.ensure_game()['enteredLobby'])
                self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), .5)


if __name__ == '__main__':
    unittest.main()
