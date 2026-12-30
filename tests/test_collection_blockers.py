from tests.consensus_fixtures import VERIFIED_SAFE, TEST_UID
import copy
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from PIL import Image

import automation
import production
from scripts import auto_trade, round_runtime
from scripts.games import delta_force as game


class CollectionBlockerTests(unittest.TestCase):
    def test_reward_must_clear_before_recording_or_moving_to_another_station(self):
        title = {'text': '获得奖励', 'box': {'x': 958, 'y': 251}}
        prompt = {'text': '继续', 'box': {'x': 976, 'y': 1032}}
        reward = [title, prompt]
        overview = {'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'before.png', 'ocr': {'items': []}}
        after = {**overview, 'screenshotPath': 'after.png', 'stationLevels': {'tech_center': 1, 'workbench': 3}}
        stuck = {'success': False, 'screenshotPath': 'reward.png'}
        for frames, keys, collected in [
            ([reward, reward, after], 2, True),
            ([reward, reward, reward], 2, False),
            ([reward, [prompt]], 1, False),
            ([reward, [title]], 1, False),
            ([reward, reward + [{'text': '确认支付', 'box': {'x': 960, 'y': 800}}]], 1, False),
            ([reward, {**after, 'cnuid': '222222222222'}], 1, False),
            ([[]], 0, False),
        ]:
            with self.subTest(frames=frames), game.production_account(TEST_UID), patch.multiple(game,
                _load_production_state=Mock(return_value={'stations': {}}),
                _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
                check_teqinchu_overview=Mock(side_effect=[overview] + [
                    frame if isinstance(frame, dict) else stuck for frame in frames[1:]]),
                check_station_complete=Mock(return_value={'stationButton': {'x': 239, 'y': 266},
                    'complete': True, 'screenshotPath': 'before.png'}),
                click_collect_button_if_visible=Mock(return_value={'clicked': False}),
                check_teqinchu_idle_slot=Mock(side_effect=[stuck, {**after, 'idleSlotFound': True}]),
                read_rapidocr_items=Mock(side_effect=[{'items': f} for f in frames if isinstance(f, list)]),
                take_screenshot=Mock(return_value='transition.png'), press_key=Mock(return_value=True),
                click=Mock(return_value=True), _record_collected_production=Mock(),
            ), patch.object(game.time, 'sleep'):
                result = game.collect_station_if_complete('tech_center', ensure_window=False)
                self.assertEqual([c.args[0] for c in game.press_key.call_args_list], ['space'] * keys)
                game.click.assert_called_once()
                self.assertEqual(result['collected'], collected)
                if collected:
                    self.assertEqual(result.get('postRewardLevel'), 1)
                    game._record_collected_production.assert_called_once_with('tech_center', identity_verified=False)
                else:
                    self.assertIsNone(result.get('postRewardLevel'))
                    self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
                    game._record_collected_production.assert_not_called()

    def test_retry_rechecks_deadline_after_manufacturing_navigation(self):
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={}),
                collect_completed_stations=Mock(return_value={'collected': []}),
                compute_next_action=Mock(return_value={})), \
             patch.object(round_runtime, 'require_transaction', side_effect=round_runtime.RoundTimeout('240 seconds')):
            with self.assertRaises(round_runtime.RoundTimeout):
                production.run_round({'selected': []}, retry_stations=('armor_bench',))
            game.collect_completed_stations.assert_not_called()

    def test_production_entry_propagates_full_notice_without_trying_recipe(self):
        with patch.multiple(game,
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={'profitKnown': True, 'expectedProfit': 100}),
            ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
            check_station_state=Mock(return_value={'complete': True, 'state': 'complete_yellow'}),
            collect_station_if_complete=Mock(return_value={'collected': False, 'reason': 'warehouse_full',
                                                          'screenshotPath': 'notice.png'}),
            click_station_idle_slot=Mock(), click_item_by_ocr_text=Mock(),
        ):
            result = game.produce_station_item('armor_bench', 'DICH 训练头盔', ensure_window=False)
            self.assertEqual(result['reason'], 'warehouse_full')
            game.collect_station_if_complete.assert_called_once()
            game.click_item_by_ocr_text.assert_not_called()

    def test_post_click_full_notice_stops_without_space_idle_or_recording(self):
        overview = {'success': True, 'screenshotPath': 'before.png', 'ocr': {'items': []}}
        with patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'armor_bench': {
                'itemName': 'DICH 训练头盔', 'outputQuantity': 1}}}),
            _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
            check_teqinchu_overview=Mock(return_value=overview),
            check_station_complete=Mock(return_value={'stationButton': {'x': 583, 'y': 617},
                'complete': True, 'screenshotPath': 'before.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            _collection_card_matches=Mock(return_value=True),
            click=Mock(return_value=True), take_screenshot=Mock(return_value='notice.png'),
            read_rapidocr_items=Mock(return_value={'items': [{'text': '仓库空间不足'}]}),
            check_teqinchu_idle_slot=Mock(return_value={'success': False}),
            dismiss_possible_reward_overlay=Mock(), _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_station_if_complete('armor_bench', ensure_window=False)
            self.assertEqual(result.get('reason'), 'warehouse_full')
            self.assertFalse(result['collected'])
            self.assertEqual(result['screenshotPath'], 'notice.png')
            game.click.assert_called_once()
            game.check_teqinchu_idle_slot.assert_not_called()
            game.dismiss_possible_reward_overlay.assert_not_called()
            game._record_collected_production.assert_not_called()

    def test_full_notice_is_checked_even_without_a_tracked_name(self):
        with patch.object(game, 'take_screenshot', return_value='notice.png'), \
             patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': [{'text': '仓库空间不足'}]}), \
             patch.object(game, 'click_text_by_ocr', return_value={'clicked': False}) as click_text, \
             patch.object(game, 'click_button', return_value={'clicked': False}) as click_button:
            self.assertEqual(game.click_collect_button_if_visible().get('reason'), 'warehouse_full')
        click_text.assert_not_called()
        click_button.assert_not_called()

    def test_aggregate_preserves_full_reason_and_evidence(self):
        blocked = {'station': 'armor_bench', 'collected': False,
                   'reason': 'warehouse_full', 'screenshotPath': 'notice.png'}
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
            collect_station_if_complete=Mock(return_value=blocked),
            take_screenshot=Mock(return_value='final.png'), record_collection=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_completed_stations(skip_stations=game.STATIONS[:-1])
        self.assertEqual(result.get('warehouseFull'), ['armor_bench'])
        self.assertEqual(result.get('reason'), 'warehouse_full')
        self.assertEqual(result['steps'][-1], blocked)

    def test_round_defers_production_when_collection_needs_space(self):
        blocked = {'collected': [], 'warehouseFull': ['armor_bench'], 'reason': 'warehouse_full'}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={}),
                collect_completed_stations=Mock(return_value=blocked),
                produce_station_items=Mock(return_value={'success': True}), compute_next_action=Mock(return_value={})):
            result = production.run_round({'selected': [
                {'station': 'armor_bench', 'itemName': 'A', 'economics': {}}]})
            game.produce_station_items.assert_not_called()
        self.assertEqual(result.get('warehouseFull'), ['armor_bench'])
        self.assertEqual(result.get('reason'), 'warehouse_full')

    def _run_post_click_settle_case(self, first_items, settled_items, *, ov_after=None, idle_after=None):
        image = Image.new('RGB', (1920, 1080))
        ov_before = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov0.png',
            'stationLevels': {'armor_bench': 1},
            'ocr': {'items': [{'text': '防具台', 'box': {'x': 583, 'y': 617}},
                              {'text': 'GIR野战胸挂', 'box': {'x': 542, 'y': 709}}]},
        }
        ov_next = ov_after or {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'post_space.png',
            'stationLevels': {'armor_bench': 1},
            'ocr': {'items': [{'text': '防具台', 'box': {'x': 583, 'y': 617}},
                              {'text': '空闲中', 'box': {'x': 634, 'y': 799}}]},
        }
        idle_returns = [{'success': False, 'screenshotPath': 'post_click.png'}]
        if idle_after is not None:
            idle_returns.append(idle_after)
        else:
            idle_returns.append({'success': True, 'screenshotPath': 'post_space.png'})
        ocr_calls = [{'items': first_items}]
        if settled_items is not None:
            ocr_calls.append({'items': settled_items})
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'armor_bench': {
                'itemName': 'GIR野战胸挂', 'outputQuantity': 1}}}),
            take_screenshot=Mock(side_effect=['post_click.png', 'settled.png', 'post_space.png']),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=ov_next),
            check_station_complete=Mock(return_value={'stationButton': {'x': 583, 'y': 617},
                'complete': True, 'screenshotPath': 'ov0.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            click=Mock(return_value=True),
            read_rapidocr_items=Mock(side_effect=ocr_calls),
            check_teqinchu_idle_slot=Mock(side_effect=idle_returns),
            press_key=Mock(return_value=True),
            _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_station_if_complete('armor_bench', ensure_window=False, overview=ov_before)
            return result, {
                'take_screenshot': game.take_screenshot.call_count,
                'read_rapidocr_items': game.read_rapidocr_items.call_count,
                'click': game.click.call_count,
                'press_key': [c.args[0] for c in game.press_key.call_args_list],
                'recorded': list(game._record_collected_production.call_args_list),
            }

    def test_mid_fade_in_reward_overlay_settles_once_and_collects(self):
        # Round 109 screenshot_20261216_043536_613.png: [Space] 继续 visible while 获得奖励 fades in.
        fading = [
            {'text': f'CN UID:{TEST_UID}_202612160435', 'box': {'x': 183, 'y': 15}},
            {'text': 'L', 'box': {'x': 831, 'y': 249}},
            {'text': '继续', 'box': {'x': 977, 'y': 1032}},
        ]
        settled = [
            {'text': '获得奖励', 'box': {'x': 958, 'y': 251}},
            {'text': '继续', 'box': {'x': 977, 'y': 1032}},
        ]
        result, counts = self._run_post_click_settle_case(fading, settled)
        self.assertTrue(result['collected'])
        self.assertEqual(counts['click'], 1)
        self.assertEqual(counts['press_key'], ['space'])
        self.assertEqual(counts['take_screenshot'], 3)  # post_click + settled + post_space
        self.assertEqual(counts['read_rapidocr_items'], 2)  # post_click + settled (reused)
        self.assertEqual(len(counts['recorded']), 1)
        self.assertEqual(counts['recorded'][0].args, ('armor_bench',))
        self.assertEqual(counts['recorded'][0].kwargs, {'identity_verified': True})

    def test_prompt_only_screen_still_refuses_space_after_settle_recheck(self):
        prompt_only = [{'text': '继续', 'box': {'x': 977, 'y': 1032}}]
        result, counts = self._run_post_click_settle_case(
            prompt_only, prompt_only,
            idle_after={'success': False, 'screenshotPath': 'settled.png'},
        )
        self.assertFalse(result['collected'])
        self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
        self.assertEqual(result['screenshotPath'], 'settled.png')
        self.assertEqual(counts['press_key'], [])
        self.assertEqual(counts['recorded'], [])

    def test_system_or_combat_post_click_stops_immediately_without_settle_recheck(self):
        combat = [{'text': '确认支付', 'box': {'x': 960, 'y': 800}}]
        result, counts = self._run_post_click_settle_case(combat, None)
        self.assertFalse(result['collected'])
        self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
        self.assertEqual(counts['take_screenshot'], 1)
        self.assertEqual(counts['read_rapidocr_items'], 1)
        self.assertEqual(counts['press_key'], [])
        self.assertEqual(counts['recorded'], [])

    def test_late_warehouse_full_notice_on_settle_recheck_stops_safely(self):
        fading = [{'text': '继续', 'box': {'x': 977, 'y': 1032}}]
        full = [{'text': '仓库空间不足', 'box': {'x': 960, 'y': 180}}]
        result, counts = self._run_post_click_settle_case(fading, full)
        self.assertFalse(result['collected'])
        self.assertEqual(result['reason'], 'warehouse_full')
        self.assertEqual(result['screenshotPath'], 'settled.png')
        self.assertEqual(counts['press_key'], [])
        self.assertEqual(counts['recorded'], [])

    def test_stale_ledger_mismatch_collects_untracked_without_creating_sale_batch(self):
        image = Image.new('RGB', (1920, 1080))
        ov_before = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov0.png',
            'stationLevels': {'tech_center': 1},
            'ocr': {'items': [{'text': '技术中心', 'box': {'x': 239, 'y': 266}},
                              {'text': '多用途战术增高架', 'box': {'x': 209, 'y': 357}}]},
        }
        collect_btn = Mock(return_value={'clicked': False})
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'tech_center': {
                'itemName': 'Osight微型瞄准镜', 'outputQuantity': 1}}}),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=ov_before),
            check_station_complete=Mock(return_value={'stationButton': {'x': 239, 'y': 266},
                'complete': True, 'screenshotPath': 'ov0.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            click=Mock(return_value=True),
            click_collect_button_if_visible=collect_btn,
            check_teqinchu_idle_slot=Mock(return_value={'success': True, 'screenshotPath': 'idle.png'}),
            read_rapidocr_items=Mock(return_value={'items': [{'text': '多用途战术增高架'}]}),
            _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_station_if_complete('tech_center', ensure_window=False, overview=ov_before)
            self.assertTrue(result['collected'])
            self.assertIsNone(collect_btn.call_args.kwargs['expected_item_name'])
            game._record_collected_production.assert_called_once_with('tech_center', identity_verified=False)

    def test_unreadable_card_title_still_blocks_tracked_collection(self):
        image = Image.new('RGB', (1920, 1080))
        ov_before = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov0.png',
            'stationLevels': {'tech_center': 1},
            'ocr': {'items': [{'text': '技术中心', 'box': {'x': 239, 'y': 266}}]},
        }
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'tech_center': {
                'itemName': 'Osight微型瞄准镜', 'outputQuantity': 1}}}),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=ov_before),
            check_station_complete=Mock(return_value={'stationButton': {'x': 239, 'y': 266},
                'complete': True, 'screenshotPath': 'ov0.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            click=Mock(return_value=True),
            read_rapidocr_items=Mock(return_value={'items': []}),
            _record_collected_production=Mock(),
        ):
            result = game.collect_station_if_complete('tech_center', ensure_window=False, overview=ov_before)
            self.assertFalse(result['collected'])
            self.assertEqual(result['reason'], 'collection_card_name_not_verified')
            game.click.assert_not_called()
            game._record_collected_production.assert_not_called()

    def test_post_reward_overview_missing_cnuid_settles_once_before_failing(self):
        # 2026-12-30 14:37:17: all 4 stations visible after Space while top CNUID bar is still sliding in.
        reward = [{'text': '获得奖励', 'box': {'x': 958, 'y': 251}}, {'text': '继续', 'box': {'x': 976, 'y': 1032}}]
        ov_before = {'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'before.png', 'ocr': {'items': []}}
        ov_sliding = {'success': True, 'cnuid': None, 'screenshotPath': 'sliding.png', 'ocr': {'items': []},
                      'stationLevels': {'tech_center': 1}}
        ov_settled = {'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'settled.png', 'ocr': {'items': []},
                      'stationLevels': {'tech_center': 1}}
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {}}),
            _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
            check_teqinchu_overview=Mock(side_effect=[ov_before, ov_sliding, ov_settled]),
            check_station_complete=Mock(return_value={'stationButton': {'x': 239, 'y': 266},
                'complete': True, 'screenshotPath': 'before.png'}),
            click_collect_button_if_visible=Mock(return_value={'clicked': False}),
            check_teqinchu_idle_slot=Mock(side_effect=[
                {'success': False, 'screenshotPath': 'reward.png'},
                {'success': True, 'screenshotPath': 'settled.png', 'idleSlotFound': True},
            ]),
            read_rapidocr_items=Mock(return_value={'items': reward}),
            take_screenshot=Mock(return_value='sliding.png'),
            press_key=Mock(return_value=True),
            click=Mock(return_value=True),
            _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_station_if_complete('tech_center', ensure_window=False)
            self.assertTrue(result['collected'])
            self.assertEqual([c.args[0] for c in game.press_key.call_args_list], ['space'])
            self.assertEqual(game.check_teqinchu_overview.call_count, 3)


class WarehouseRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.state = {'stations': {}, 'saleBatches': {
            'batch': {'status': 'pending', 'itemName': '成品'}}}
        self.blocked = {'cnuid': TEST_UID, 'collected': {'collected': [], 'warehouseFull': ['armor_bench']},
                        'warehouseFull': ['armor_bench'], 'reason': 'warehouse_full', 'state': {}}
        self.prepared = {'gameRequired': True, 'plan': {'selected': []},
                         'curves': {'成品': {'current': 100}}}
        self.stack.enter_context(patch.object(game, '_load_production_state', return_value=self.state))
        self.stack.enter_context(patch.object(automation.daily_strategy, 'cached_curve', return_value={}))
        self.run = self.stack.enter_context(patch.object(production, 'run_round',
            side_effect=[copy.deepcopy(self.blocked), {
                'cnuid': TEST_UID, 'collected': {'collected': ['armor_bench'], 'warehouseFull': []},
                'warehouseFull': [], 'production': {'success': True}, 'state': {}}]))
        self.rule = {'eligible': True, 'minimumNetUnitPrice': 1, 'grossFloor': 1}
        self.stack.enter_context(patch.object(automation.daily_strategy, 'sale_rule', return_value=self.rule))
        self.sale = self.stack.enter_context(patch.object(automation, 'sell_batch',
            return_value={'status': 'listed', 'result': {'success': True}}))
        self.back = self.stack.enter_context(patch.object(auto_trade, 'return_to_manufacturing'))
        self.deadline = self.stack.enter_context(patch.object(round_runtime, 'require_transaction'))

    def test_confirmed_sale_precedes_one_targeted_collection_retry(self):
        order = []
        self.run.side_effect = lambda *a, **kw: (order.append(('round', kw)),
            copy.deepcopy(self.blocked) if len(order) == 1 else {
                'cnuid': TEST_UID, 'collected': {'collected': ['armor_bench']}, 'warehouseFull': [], 'state': {}})[1]
        self.sale.side_effect = lambda *a, **kw: (order.append(('sale', kw)),
            {'status': 'listed', 'result': {'success': True}})[1]
        result = automation.run_cycle(self.prepared)
        self.assertEqual([o[0] for o in order], ['round', 'sale', 'round'])
        self.assertEqual(order[-1][1]['retry_stations'], ('armor_bench',))
        self.assertEqual(result['warehouseFull'], [])
        self.assertEqual(len(result['sales']), 1)
        self.deadline.assert_called()
        self.assertIs(self.sale.call_args.kwargs['rule'], self.rule)

    def test_no_eligible_sale_leaves_full_station_without_retry(self):
        self.rule['eligible'] = False
        result = automation.run_cycle(self.prepared)
        self.run.assert_called_once()
        self.sale.assert_not_called()
        self.back.assert_not_called()
        self.assertEqual(result['warehouseFull'], ['armor_bench'])

    def test_no_prepared_history_never_enables_warehouse_recovery_sale(self):
        with patch.object(automation.daily_strategy, 'cached_curve', return_value=None):
            result = automation.run_cycle(self.prepared)
        self.run.assert_called_once()
        self.sale.assert_not_called()
        self.assertEqual(result['warehouseFull'], ['armor_bench'])

    def test_unconfirmed_sale_does_not_retry_collection(self):
        self.sale.return_value = {'status': 'waiting_price'}
        result = automation.run_cycle(self.prepared)
        self.run.assert_called_once()
        self.assertEqual(result['warehouseFull'], ['armor_bench'])

    def test_ambiguous_listing_stops_before_collection_retry(self):
        self.sale.side_effect = RuntimeError('上架结果待核对')
        with self.assertRaisesRegex(RuntimeError, '待核对'):
            automation.run_cycle(self.prepared)
        self.run.assert_called_once()

    def test_deadline_after_confirmed_sale_prevents_collection_retry(self):
        self.deadline.side_effect = [None, round_runtime.RoundTimeout('240 seconds')]
        with self.assertRaises(round_runtime.RoundTimeout):
            automation.run_cycle(self.prepared)
        self.run.assert_called_once()
        self.sale.assert_called_once()

    def test_retry_still_full_is_not_attempted_again(self):
        self.run.side_effect = [copy.deepcopy(self.blocked), copy.deepcopy(self.blocked)]
        result = automation.run_cycle(self.prepared)
        self.assertEqual(self.run.call_count, 2)
        self.sale.assert_called_once()
        self.assertEqual(result['warehouseFull'], ['armor_bench'])
