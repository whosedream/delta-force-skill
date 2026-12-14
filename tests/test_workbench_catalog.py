import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import automation
import production
from scripts import round_runtime, workbench_catalog as catalog
from scripts.price_trends import CHINA
from scripts.games import delta_force as game


class WorkbenchCatalogTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(CHINA).replace(microsecond=0, second=0)
        self.recipe = dict(place='workbench', requiredLevel=1, isSpecialOpsVisible=True,
                           output=dict(name='测试物品', objectId='10'), perCount=10,
                           materialsCount=1, materials=[dict(name='原料', objectId='20', requiredCount=1)],
                           durationsByLevel={'1': {'duration_seconds': 7200}}, durationSeconds=300,
                           feeRate=.13)
        self.material = dict(itemName='原料', itemID=20, perPrice=100)
        self.curve = dict(objectID=10, current=50, median=40, timestamp=self.now.isoformat())

    def build(self):
        body = 'initialRecipes: ' + json.dumps([self.recipe]) + ', stale: false'
        market = dict(version=self.now.strftime('%Y%m%d%H%M'),
                      products=[dict(totalMaterialLists=[self.material])])
        with patch.object(catalog, 'fetch_curves', return_value={'测试物品': self.curve}):
            return catalog.select(body, market, self.now)

    def test_uses_workbench_level_time_and_verified_market_cost(self):
        result = self.build()
        self.assertEqual(result['economics']['durationSeconds'], 7200)
        self.assertEqual(result['economics']['estimatedCost'], 100)
        self.assertAlmostEqual(result['conservativeRevenue'], 348)
        self.assertEqual(result['economics']['outputQuantity'], 10)

    def test_requires_exact_identity_freshness_and_positive_profit(self):
        for target, key, bad in [(self.material, 'itemID', 21), (self.material, 'itemName', '原料A'),
                                 (self.material, 'perPrice', 450), (self.curve, 'objectID', 11),
                                 (self.curve, 'timestamp', (self.now - timedelta(minutes=41)).isoformat()),
                                 (self.recipe, 'requiredLevel', 2), (self.recipe, 'isSpecialOpsVisible', False)]:
            with self.subTest(key=key), patch.dict(target, {key: bad}):
                self.assertIsNone(self.build())

    def test_preview_stops_before_ledger_sync_collection_or_manufacture(self):
        overview = {'success': True, 'cnuid': '123456789012', 'stationLevels': {'workbench': 1}}
        state = {'saleBatches': {}, 'stations': {}}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': True, 'overview': overview}), \
             patch.object(game, '_load_production_state', return_value=state), \
             patch.object(game, '_save_production_state', side_effect=AssertionError('ledger write')), \
             patch.object(game, 'collect_completed_stations', side_effect=AssertionError('collection')), \
             patch.object(game, 'produce_station_items', side_effect=AssertionError('production')), \
             patch.object(game, 'preview_workbench', create=True) as inspect:
            production.run_round({'selected': [self.build()]}, workbench_preview=True)
            inspect.assert_called_once()

    def test_preview_never_enters_sales_or_records_completion(self):
        session = MagicMock()
        session.elapsed.return_value = 15
        session.data = {'spent': 0, 'id': 'preview'}
        plan = {'sourceVersion': 'test', 'selected': [self.build()], 'skipped': []}
        with tempfile.TemporaryDirectory() as temp, patch.object(automation, 'ROOT', Path(temp)), \
             patch.object(catalog, 'prepare', return_value=plan), \
             patch.object(production, 'read_settings', return_value={'source': 'kkrb', 'station_levels': {'workbench': 1}}), \
             patch.object(automation, 'run_cycle', side_effect=AssertionError('normal cycle')), \
             patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
             patch.object(automation.round_runtime, 'RoundSession') as factory, \
             patch('scripts.desktop_runtime.close_game', return_value={'closed': True}), \
             patch.object(production, 'run_round') as run:
            factory.return_value.__enter__.return_value = session
            result = automation.run_daily_cycle({'workbench_preview': True, 'round_purchase_limit': 1000000})
            self.assertTrue(run.call_args.kwargs['workbench_preview'])
            self.assertEqual(result['status'], 'preview')
            self.assertFalse(result['sales'])
            session.finish.assert_called_once_with(False)

    def test_detail_requires_live_title_quantity_duration_and_net_price(self):
        item = self.build()
        def word(text, x, y):
            return {'text': text, 'box': {'x': x, 'y': y}}
        uid = '123456789012'
        words = [word('CN UID:' + uid, 150, 14), word('测试物品 * 10', 833, 178),
                 word('材料', 630, 880), word('02:00:00', 1680, 895),
                 word('参考价格税后价', 720, 264), word('37', 940, 264)]
        self.assertEqual(catalog.check_detail(words, uid, item), 37)
        for index, value in [(0, 'CN UID:111111111111'), (1, '测试物品 * 1'), (1, '测试物品A * 10'),
                             (3, '01:00:00'), (4, '参考价格'), (5, '1')]:
            with self.subTest(index=index), patch.dict(words[index], {'text': value}):
                with self.assertRaises(ValueError):
                    catalog.check_detail(words, uid, item)

    def test_single_slot_fill_rejects_wrong_name_extra_amount_or_quantity(self):
        item = self.build()
        row = [{'text': '原料', 'box': {'x': 86, 'y': 110}},
               {'text': '100', 'box': {'x': 865, 'y': 130}},
               {'text': '交易行', 'box': {'x': 86, 'y': 146}}]
        catalog.check_fill(row, item, 100)
        # Direct coin purchase from Quartermaster (军需处) is allowed; barter channels stay rejected.
        with patch.dict(row[2], {'text': '军需处'}):
            catalog.check_fill(row, item, 100)
        for bad_channel in ('军需处兑换', '前去兑换', '暂无售卖', '未知渠道'):
            with self.subTest(channel=bad_channel), patch.dict(row[2], {'text': bad_channel}):
                with self.assertRaises(ValueError):
                    catalog.check_fill(row, item, 100)
        for text in ('原料A', '原料*2', '原料*10'):
            with patch.dict(row[0], {'text': text}), self.assertRaises(ValueError):
                catalog.check_fill(row, item, 100)
        for other in (row[:2], row + row, row + [{'text': '其他材料', 'box': {'x': 80, 'y': 220}}]):
            with self.assertRaises(ValueError):
                catalog.check_fill(other, item, 100)

    def test_trial_does_not_bind_or_navigate_if_overview_account_changed(self):
        plan = {'trialAccount': '111111111111', 'selected': [self.build()]}
        overview = {'success': True, 'cnuid': '222222222222', 'stationLevels': {'workbench': 1}}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': True, 'overview': overview}), \
             patch.object(game, 'production_account', side_effect=AssertionError('account changed')), \
             self.assertRaises(game.UnsafeNavigation):
            production.run_round(plan, workbench_trial=True)

    def test_trial_cannot_repeat_when_workbench_is_already_recorded(self):
        plan = {'trialAccount': '111111111111', 'selected': [self.build()]}
        overview = {'success': True, 'cnuid': plan['trialAccount'], 'stationLevels': {'workbench': 1}}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), \
             patch.object(game, 'ensure_manufacturing', return_value={'safe': True, 'overview': overview}), \
             patch.object(game, '_load_production_state', return_value={'stations': {'workbench': {}}, 'saleBatches': {}}), \
             patch.object(game, 'click_station_idle_slot', side_effect=AssertionError('duplicate')), \
             self.assertRaisesRegex(RuntimeError, '禁止重复试产'):
            production.run_round(plan, workbench_trial=True)

    def test_trial_rechecks_the_final_dialog_before_reserving_payment(self):
        item = self.build()
        def dialog(name):
            return {'items': [{'text': name, 'box': {'x': 86, 'y': 110}},
                              {'text': '100', 'box': {'x': 865, 'y': 130}},
                              {'text': '交易行', 'box': {'x': 86, 'y': 146}}]}
        image = Mock(width=1920, height=1080)
        for final_name, amount, limit, allow in [('原料B', 100, 1000, False), ('原料', 110, 1000, False),
                                                 ('原料', 100, 99, False), ('原料', 100, 1000, True)]:
            with self.subTest(name=final_name, price=amount, budget=limit), tempfile.TemporaryDirectory() as temp, \
                 patch.object(round_runtime, 'PATH', Path(temp) / 'round.json'), \
                 round_runtime.RoundSession(limit) as session, patch.object(game.time, 'sleep'), \
                 patch.multiple(game, detect_text_by_ocr=Mock(return_value={'found': True}),
                    click_text_by_ocr=Mock(return_value={'clicked': True}), press_key=Mock(),
                    read_screen_metric=Mock(side_effect=[{'success': True, 'value': n, 'screenshotPath': 'offline'}
                                                        for n in (100, amount)]),
                    _load_screenshot=Mock(return_value=image),
                    read_rapidocr_items=Mock(side_effect=[dialog('原料'), dialog(final_name)]),
                    click_fill_confirm=Mock(return_value={'clicked': True})):
                session.start()
                args = dict(expected_revenue=370, conservative_revenue=348, recipe_materials=item['materials'],
                            item_name=item['itemName'], pilot=item)
                if amount != 100 or final_name != '原料':
                    with self.assertRaises(ValueError):
                        game.prepare_materials_if_needed(**args)
                else:
                    outcome = game.prepare_materials_if_needed(**args)
                    if allow:
                        self.assertTrue(outcome['success'])
                        self.assertEqual(session.data['purchases'][0]['status'], 'confirmed')
                    else:
                        self.assertEqual(outcome['reason'], 'round_budget_exceeded')
                self.assertEqual(game.click_fill_confirm.call_count, int(allow))
                self.assertEqual(session.data['spent'], 100 if allow else 0)
                self.assertEqual(len(session.data['purchases']), int(allow))

    def test_multilevel_multimaterial_catalog_and_rank_plan_integration(self):
        from scripts import daily_strategy
        rows = [
            dict(
                place='workbench', requiredLevel=1, isSpecialOpsVisible=True,
                output=dict(name='双料穿甲弹', objectId='101', currentPrice=500), perCount=100,
                materialsCount=2,
                materials=[
                    dict(name='角磨机', objectId='201', requiredCount=2),
                    dict(name='燃油', objectId='202', requiredCount=1),
                ],
                durationsByLevel={'1': {'duration_seconds': 27000}, '2': {'duration_seconds': 18000}, '3': {'duration_seconds': 18000}},
                feeRate=0.13,
            ),
            dict(
                place='workbench', requiredLevel=2, isSpecialOpsVisible=True,
                output=dict(name='二级高爆弹', objectId='102', currentPrice=800), perCount=100,
                materialsCount=2,
                materials=[
                    dict(name='角磨机', objectId='201', requiredCount=1),
                    dict(name='缺失材料', objectId='999', requiredCount=1),
                ],
                durationsByLevel={'1': {'duration_seconds': 36000}, '2': {'duration_seconds': 24000}, '3': {'duration_seconds': 18000}},
                feeRate=0.13,
            ),
            dict(
                place='workbench', requiredLevel=1, isSpecialOpsVisible=True,
                output=dict(name='兑换配方', objectId='103', currentPrice=900), perCount=100,
                materialsCount=1,
                materials=[dict(name='军需处兑换券', objectId='203', requiredCount=1)],
                durationsByLevel={'1': {'duration_seconds': 18000}, '2': {'duration_seconds': 18000}, '3': {'duration_seconds': 18000}},
                feeRate=0.13,
            ),
        ]
        market = dict(
            success=True,
            version=self.now.strftime('%Y%m%d%H%M'),
            products=[dict(totalMaterialLists=[
                dict(itemName='角磨机', itemID=201, perPrice=4000),
                dict(itemName='燃油', itemID=202, perPrice=20000),
                dict(itemName='军需处兑换券', itemID=203, perPrice=1000),
            ])],
        )
        lv1 = catalog.enrich_workbench_candidates(market, station_level=1, catalog_rows=rows, now=self.now)
        lv2 = catalog.enrich_workbench_candidates(market, station_level=2, catalog_rows=rows, now=self.now)
        self.assertEqual([c['itemName'] for c in lv1], ['双料穿甲弹'])
        self.assertEqual(lv1[0]['economics']['estimatedCost'], 28000)
        self.assertEqual(lv1[0]['economics']['durationSeconds'], 27000)
        self.assertEqual(lv2[0]['economics']['durationSeconds'], 18000)

        # rank_plan verifies objectID against KKRB curve and computes conservative hourly profit.
        plan = {'selected': lv1, 'skipped': []}
        bad_curves = {'双料穿甲弹': {'objectID': '999', 'current': 500, 'median': 500, 'timestamp': self.now.isoformat()}}
        rejected = daily_strategy.rank_plan(plan, bad_curves)
        self.assertEqual(rejected['selected'], [])
        self.assertEqual(rejected['skipped'][-1]['reason'], 'catalog_object_id_mismatch')

        good_curves = {'双料穿甲弹': {'objectID': '101', 'current': 500, 'median': 450, 'timestamp': self.now.isoformat()}}
        ranked = daily_strategy.rank_plan(plan, good_curves)
        self.assertEqual(len(ranked['selected']), 1)
        picked = ranked['selected'][0]
        self.assertAlmostEqual(picked['economics']['expectedRevenue'], 43500.0)
        self.assertAlmostEqual(picked['conservativeRevenue'], 39150.0)
        self.assertGreater(picked['conservativeHourProfit'], 0)

    def test_proportional_roi_detail_and_multimaterial_check_fill_at_2560x1440(self):
        item = {
            'itemName': '双料穿甲弹',
            'materials': [
                {'itemName': '角磨机', 'count': 2, 'perPrice': 4000},
                {'itemName': '燃油', 'count': 1, 'perPrice': 20000},
            ],
            'economics': {'outputQuantity': 100, 'durationSeconds': 18000, 'estimatedCost': 28000},
            'validUntil': (self.now + timedelta(hours=1)).isoformat(),
        }
        sx, sy = 2560 / 1920, 1440 / 1080
        uid = '123456789012'
        words = [
            {'text': 'CN UID:' + uid, 'box': {'x': int(150 * sx), 'y': int(14 * sy)}},
            {'text': '双料穿甲弹 * 100', 'box': {'x': int(833 * sx), 'y': int(178 * sy)}},
            {'text': '材料', 'box': {'x': int(630 * sx), 'y': int(880 * sy)}},
            {'text': '05:00:00', 'box': {'x': int(1680 * sx), 'y': int(895 * sy)}},
            {'text': '参考价格税后价', 'box': {'x': int(720 * sx), 'y': int(264 * sy)}},
            {'text': '435', 'box': {'x': int(940 * sx), 'y': int(264 * sy)}},
        ]
        self.assertEqual(catalog.check_detail(words, uid, item, image_size=(2560, 1440)), 435)

        cw, ch = int(2560 * 0.50), int(1440 * 0.42)
        csx, csy = cw / 960, ch / 454
        fill_words = [
            {'text': '角磨机x2', 'box': {'x': int(80 * csx), 'y': int(110 * csy)}},
            {'text': '交易行', 'box': {'x': int(80 * csx), 'y': int(145 * csy)}},
            {'text': '8,000', 'box': {'x': int(860 * csx), 'y': int(125 * csy)}},
            {'text': '燃油', 'box': {'x': int(80 * csx), 'y': int(220 * csy)}},
            {'text': '军需处', 'box': {'x': int(80 * csx), 'y': int(255 * csy)}},
            {'text': '20,000', 'box': {'x': int(860 * csx), 'y': int(235 * csy)}},
        ]
        catalog.check_fill(fill_words, item, 28000, crop_size=(cw, ch))
        with patch.dict(fill_words[4], {'text': '前去兑换'}), self.assertRaises(ValueError):
            catalog.check_fill(fill_words, item, 28000, crop_size=(cw, ch))

    def test_build_multilevel_plan_enriches_workbench_and_fails_soft_on_catalog_error(self):
        market = dict(
            success=True,
            version=self.now.strftime('%Y%m%d%H%M'),
            products=[dict(totalMaterialLists=[dict(itemName='燃油', itemID=202, perPrice=20000)])],
        )
        rows = [dict(
            place='workbench', requiredLevel=1, isSpecialOpsVisible=True,
            output=dict(name='目录新配方', objectId='501', currentPrice=500), perCount=100,
            materialsCount=1, materials=[dict(name='燃油', objectId='202', requiredCount=1)],
            durationsByLevel={'1': {'duration_seconds': 27000}, '2': {'duration_seconds': 18000}, '3': {'duration_seconds': 18000}},
            feeRate=0.13,
        )]
        settings = {
            'source': 'kkrb', 'metric': 'hour', 'max_price_age_minutes': 120,
            'station_levels': {'tech_center': 1, 'workbench': 2, 'pharmacy_station': 1, 'armor_bench': 1},
        }
        base_plan = {'selected': [], 'skipped': [{'station': 'workbench', 'reason': 'none'}], 'sourceVersion': market['version']}
        with patch.object(production, 'build_plan', return_value=base_plan), \
             patch.object(production, '_LAST_KKRB_FETCH', market):
            enriched = production.build_multilevel_plan(settings, catalog_rows=rows)
        self.assertEqual([i['itemName'] for i in enriched['plansByLevel']['1']['selected']], ['目录新配方'])
        self.assertEqual(enriched['plansByLevel']['1']['selected'][0]['economics']['durationSeconds'], 27000)
        self.assertEqual(enriched['plansByLevel']['2']['selected'][0]['economics']['durationSeconds'], 18000)

        # Network outage on Yunmaku must NEVER crash build_multilevel_plan.
        with patch.object(production, 'build_plan', return_value=base_plan), \
             patch.object(production, '_LAST_KKRB_FETCH', market), \
             patch.object(catalog, 'fetch_workbench_catalog_rows', side_effect=OSError('network down')):
            fallback = production.build_multilevel_plan(settings)
        self.assertEqual(fallback['plansByLevel']['1']['selected'], [])
