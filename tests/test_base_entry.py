import unittest
from unittest.mock import Mock, patch
from PIL import Image
from scripts.games import delta_force as game

class BaseEntryTests(unittest.TestCase):
    def test_return_to_action_promotion_continues_only_with_bottom_prompt(self):
        for bottom, should_press in ((['继续'], True), ([], False)):
            with self.subTest(bottom=bottom), patch.multiple(game,
                take_screenshot=Mock(return_value='return-promotion.png'),
                _load_screenshot=Mock(return_value=Image.new('RGB', (1920,1080))),
                _ocr_texts=Mock(side_effect=[['重返行动','烽火地带，连接通信...','前往领取','继续'], bottom, []]),
                activate_window=Mock(return_value=True), press_key=Mock(return_value=True),
            ), patch.object(game.time,'sleep'):
                result=game.enter_game_by_tab_prompt()
                if should_press:
                    self.assertEqual(result['reason'], 'promotion_dismissed')
                    game.press_key.assert_called_once_with('space')
                else:
                    game.press_key.assert_not_called()

    def test_unseen_event_title_uses_footer_prompt_without_claim_click(self):
        for prompt in ('继续', '跳过', '关闭'):
            with self.subTest(prompt=prompt), patch.multiple(game,
                take_screenshot=Mock(return_value='other.png'),
                _load_screenshot=Mock(return_value=Image.new('RGB', (1920,1080))),
                _ocr_texts=Mock(side_effect=[['未见过的冬季活动','前往领取',prompt], [prompt]]),
                activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(),
            ), patch.object(game.time,'sleep'):
                result = game.enter_game_by_tab_prompt()
                self.assertEqual(result['reason'], 'intro_skipped' if prompt == '跳过' else 'promotion_dismissed')
                game.press_key.assert_called_once_with('space')
                game.click.assert_not_called()

    def test_body_continue_or_transaction_combat_veto_never_dismisses(self):
        cases = [(['未见活动','继续'], []), (['未见活动','继续','退出战局'], []),
                 (['未见活动','继续','购买'], []),
                 (['游戏','视频','Esc 返回','继续'], ['继续']),
                 (['常驻','精选','选择','继续'], ['继续'])]
        for texts, footer in cases:
            with self.subTest(texts=texts), patch.multiple(game,
                take_screenshot=Mock(return_value='other.png'),
                _load_screenshot=Mock(return_value=Image.new('RGB', (1920,1080))),
                _ocr_texts=Mock(side_effect=[texts, footer, []]), activate_window=Mock(), press_key=Mock(), click=Mock(),
            ):
                self.assertFalse(game.enter_game_by_tab_prompt()['success'])
                game.press_key.assert_not_called()
                game.click.assert_not_called()

    def test_base_pause_menu_is_closed_before_using_tab_prompt_behind_it(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'), _load_screenshot=Mock(return_value=Image.new('RGB', (1920,1080))),
            _ocr_texts=Mock(return_value=['离开特勤处','退出游戏','Tab','开始游戏']),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True),
        ), patch.object(game.time,'sleep'):
            self.assertEqual(game.enter_game_by_tab_prompt()['reason'],'base_pause_dismissed')
            game.press_key.assert_called_once_with('esc')

    def test_verified_manufacturing_menu_sends_no_extra_space_before_production(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success':True}),
            check_game_safe_for_automation=Mock(return_value={'safe':True}),
            dismiss_possible_reward_overlay=Mock(),
            produce_station_item=Mock(return_value={'success':True}),
            _ensure_teqinchu_overview=Mock(return_value=({'success':True},[])),
            take_screenshot=Mock(return_value='frame.png'),
        ), patch.object(game.time,'sleep'):
            self.assertTrue(game.produce_station_items({'workbench':'test item'})['success'])
            game.dismiss_possible_reward_overlay.assert_not_called()
            game.produce_station_item.assert_called_once()

    def test_manufacturing_tab_transition_is_reobserved_without_extra_click(self):
        with patch.multiple(game,
            check_teqinchu_overview=Mock(side_effect=[{'success':False},{'success':False},{'success':True}]),
            check_teqinchu_idle_slot=Mock(return_value={'success':False}),
            enter_game_by_tab_prompt=Mock(return_value={'success':True}),
            detect_text_by_ocr=Mock(return_value={'found':True,'bestMatch':{'matchType':'exact'}}),
            click_text_by_ocr=Mock(return_value={'clicked':True}),
        ), patch.object(game.time,'sleep'):
            self.assertTrue(game.check_game_safe_for_automation()['safe'])
            game.click_text_by_ocr.assert_called_once_with('特勤处')

    def test_duty_report_uses_visible_skip_prompt_without_claim_click(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(1920,1080))),
            _ocr_texts=Mock(side_effect=[['执勤报道','领取'],['跳过']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(),
        ), patch.object(game.time,'sleep'):
            self.assertEqual(game.enter_game_by_tab_prompt()['reason'],'intro_skipped')
            game.press_key.assert_called_once_with('space')
            game.click.assert_not_called()

    def test_special_operation_promotion_is_skipped_without_starting_match(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(2560,1600))),
            _ocr_texts=Mock(side_effect=[['特別行动','开始行动','跳过'],['跳过']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(),
        ), patch.object(game.time,'sleep'):
            self.assertEqual(game.enter_game_by_tab_prompt()['reason'],'intro_skipped')
            game.press_key.assert_called_once_with('space')
            game.click.assert_not_called()

    def test_explicit_intro_skip_uses_space(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(2560,1600))),
            _ocr_texts=Mock(side_effect=[['GLOBAL THREAT INITIATIVE','跳过'],['跳过']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True),
        ), patch.object(game.time,'sleep'):
            self.assertEqual(game.enter_game_by_tab_prompt()['reason'],'intro_skipped')
            game.press_key.assert_called_once_with('space')

    def test_loading_after_promotion_is_reobserved_before_manufacturing(self):
        with patch.multiple(game,
            check_teqinchu_overview=Mock(side_effect=[{'success':False},{'success':True}]),
            check_teqinchu_idle_slot=Mock(return_value={'success':False}),
            enter_game_by_tab_prompt=Mock(side_effect=[
                {'success':False,'reason':'promotion_dismissed'},
                {'success':False,'reason':'tab_start_prompt_not_found'},
                {'success':True}]),
            detect_text_by_ocr=Mock(return_value={'found':True,'bestMatch':{'matchType':'exact'}}),
            click_text_by_ocr=Mock(return_value={'clicked':True}),
        ), patch.object(game.time,'sleep'):
            self.assertTrue(game.check_game_safe_for_automation()['safe'])
            self.assertEqual(game.enter_game_by_tab_prompt.call_count,3)

    def test_login_promotion_only_uses_continue_not_acquire(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(2560,1600))),
            _ocr_texts=Mock(side_effect=[['登录即领','前往参与'],['继续']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(),
        ), patch.object(game.time,'sleep'):
            r=game.enter_game_by_tab_prompt()
            self.assertEqual(r['reason'],'promotion_dismissed')
            self.assertFalse(r['success'])
            game.press_key.assert_called_once_with('space')
            game.click.assert_not_called()

    def test_small_tab_key_is_read_in_enlarged_prompt_region(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(2560,1600))),
            _ocr_texts=Mock(side_effect=[['研发部门'],['开始游戏','Tab'],['特勤处','交易行']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True),
        ), patch.object(game.time,'sleep'):
            self.assertTrue(game.enter_game_by_tab_prompt()['success'])
            crop=game._ocr_texts.call_args_list[1].args[0]
            self.assertEqual(crop.size,(1152,432))
            game.press_key.assert_called_once_with('tab')

    def test_department_signs_are_not_lobby_menus(self):
        self.assertFalse(game._texts_have_lobby_markers(['医疗部门','研发部门','Tab 开始游戏']))
        self.assertFalse(game._texts_have_lobby_markers(['仓库']))
        self.assertTrue(game._texts_have_lobby_markers(['交易行','特勤处','仓库']))

    def test_base_prompt_opens_menu_without_center_mouse_click(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'), _load_screenshot=Mock(return_value=Image.new('RGB', (1920,1080))),
            _ocr_texts=Mock(side_effect=[['医疗部门','研发部门','Tab','开始游戏'],['特勤处','交易行','仓库']]),
            activate_window=Mock(return_value=True), press_key=Mock(return_value=True), click=Mock(),
        ), patch.object(game.time,'sleep'):
            result=game.enter_game_by_tab_prompt()
            self.assertTrue(result['success'])
            game.press_key.assert_called_once_with('tab')
            game.click.assert_not_called()

    def test_unknown_scene_sends_no_keys(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB',(2560,1600))),
            _ocr_texts=Mock(return_value=['研发部门','撤离倒计时']), press_key=Mock(), activate_window=Mock(),
        ):
            self.assertFalse(game.enter_game_by_tab_prompt()['success'])
            game.press_key.assert_not_called()
            game.activate_window.assert_not_called()

    def test_tab_alone_does_not_make_manufacturing_safe(self):
        with patch.multiple(game,
            check_teqinchu_overview=Mock(return_value={'success':False}),
            check_teqinchu_idle_slot=Mock(return_value={'success':False}),
            enter_game_by_tab_prompt=Mock(return_value={'success':True}),
            detect_text_by_ocr=Mock(return_value={'found':False}),
            detect_button=Mock(return_value={'found':False}), click_text_by_ocr=Mock(),
        ):
            self.assertFalse(game.check_game_safe_for_automation()['safe'])
            game.click_text_by_ocr.assert_not_called()

    def test_classify_navigation_screen_uses_enlarged_tab_crop_for_base_entry(self):
        image = Image.new('RGB', (1920, 1080))
        base_items = [
            {'text': 'CN UID:111111111111_202612151518', 'box': {'x': 183, 'y': 15}},
            {'text': '开始游戏', 'box': {'x': 973, 'y': 987}},
        ]
        with patch.object(game, '_ocr_texts', return_value=['Tab', '开始游戏']) as ocr:
            self.assertEqual(game.classify_navigation_screen(image, base_items), 'base_entry')
            ocr.assert_called_once()
        with patch.object(game, '_ocr_texts', return_value=['开始游戏']):
            self.assertEqual(game.classify_navigation_screen(image, base_items), 'unknown')
        combat_items = base_items + [{'text': '退出战局', 'box': {'x': 500, 'y': 500}}]
        with patch.object(game, '_ocr_texts', side_effect=AssertionError('combat must veto before crop')):
            self.assertEqual(game.classify_navigation_screen(image, combat_items), 'unsafe')

    def test_enter_game_skips_popup_3x_crop_on_3d_base_and_tab_3x_crop_on_loading(self):
        image = Image.new('RGB', (1920, 1080))
        # 3D base frame with bottom-center 开始游戏: must only run the Tab 3x crop (864x291), not the popup 3x crop (864x228).
        base_items = [
            {'text': 'CN UID:111111111111_202612160302', 'box': {'x': 183, 'y': 15}},
            {'text': '[世界]test:hi', 'box': {'x': 197, 'y': 926}},
            {'text': '开始游戏', 'box': {'x': 973, 'y': 987}},
        ]
        seen_sizes = []

        def fake_read(img):
            seen_sizes.append(img.size)
            if img.size == (1920, 1080):
                return {'items': base_items}
            return {'items': [{'text': 'Tab'}, {'text': '开始游戏'}]}

        with patch.multiple(game,
            take_screenshot=Mock(side_effect=['base.png', 'lobby.png']),
            _load_screenshot=Mock(return_value=image),
            read_rapidocr_items=Mock(side_effect=fake_read),
            activate_window=Mock(return_value=True),
            press_key=Mock(return_value=True),
        ), patch.object(game.time, 'sleep'):
            game.enter_game_by_tab_prompt()
        # First call: full 1920x1080; second call: Tab 3x crop (864x522? no, .15w*.09h*3 = 864x291); third: post-tab full.
        self.assertEqual(seen_sizes[0], (1920, 1080))
        self.assertNotIn((864, 228), seen_sizes)
        self.assertEqual(seen_sizes[1], (864, 291))

        # Loading screen without base markers: skips Tab 3x crop completely.
        loading_sizes = []

        def fake_loading(img):
            loading_sizes.append(img.size)
            return {'items': [{'text': '正在预加载资源……', 'box': {'x': 960, 'y': 540}}, {'text': '0%', 'box': {'x': 960, 'y': 600}}]}

        with patch.multiple(game,
            take_screenshot=Mock(return_value='load.png'),
            _load_screenshot=Mock(return_value=image),
            read_rapidocr_items=Mock(side_effect=fake_loading),
        ):
            res = game.enter_game_by_tab_prompt()
        self.assertEqual(res['reason'], 'tab_start_prompt_not_found')
        self.assertNotIn((864, 291), loading_sizes)

if __name__=='__main__':unittest.main()
