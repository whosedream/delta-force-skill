import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import automation
import production
from scripts import auto_trade, daily_strategy, price_trends
from scripts.games import delta_force as game

UID = '63458337429853468975'
OTHER = '187437833003928410311'


def recipe(level):
    return {'station': 'workbench', 'itemName': f'output{level}', 'requiredLevel': level,
            'marketUnitPrice': 200, 'timestamp': datetime.now(price_trends.CHINA).isoformat(),
            'materials': [{'itemName': f'material{level}', 'count': 1, 'perPrice': 10}],
            'economics': {'expectedRevenue': 200, 'estimatedCost': 10, 'durationSeconds': 3600}}


def band():
    return {'timestamp': datetime.now(price_trends.CHINA).isoformat(), 'current': 200, 'median': 200,
            'sell': True, 'sellFloor': 190}


class MultilevelPreparationTests(unittest.TestCase):
    def test_embedded_output_curves_keep_lv1_recipes_without_material_history(self):
        now = datetime.now(price_trends.CHINA).replace(second=0, microsecond=0)
        prices = {(now - timedelta(hours=i)).strftime('%Y%m%d%H%M'): 200 for i in range(73)}
        outputs = {'tech_center': '腾龙突击步枪', 'workbench': '5.7x28mm HT',
                   'pharmacy_station': 'OE2战斗兴奋剂', 'armor_bench': 'GIR野战胸挂'}
        items = [{**recipe(1), 'station': station, 'itemName': name, 'priceCurve': prices,
                  'materials': [{'itemName': material, 'count': 1, 'perPrice': 10}]}
                 for (station, name), material in zip(outputs.items(), ('电子元件', '燃油', '药品原料', '高分子布料'))]
        level_plan = {'selected': items, 'skipped': []}
        plan = {**level_plan, 'plansByLevel': {'1': level_plan}}
        for material_history in ('absent', 'invalid'):
            with self.subTest(material_history=material_history):
                with patch.object(daily_strategy, 'fetch_curves',
                        **({'return_value': {}} if material_history == 'absent' else
                           {'side_effect': ValueError('历史行情含无效价格。')})) as fetch:
                    prepared = daily_strategy.prepare(plan, {'accounts': {}, 'lastCnuid': None}, now)
                self.assertEqual({i['station']: i['itemName'] for i in prepared['plan']['selected']}, outputs)
                self.assertEqual(len(prepared['plan']['plansByLevel']['1']['selected']), 4)
                self.assertEqual(set(prepared['curves']), set(outputs.values()))
                self.assertEqual(prepared['unavailable'], {})
                fetch.assert_not_called()

    def test_prepares_every_configured_level_without_mutating_settings(self):
        settings = {'station_levels': {'tech_center': 0, 'workbench': 3, 'pharmacy_station': 2, 'armor_bench': 1}}
        before = copy.deepcopy(settings)
        with patch.object(production, 'build_plan', side_effect=lambda s: {'selected': [recipe(s['station_levels']['workbench'])],
            'skipped': [], 'sourceVersion': 'test'}) as build:
            plan = production.build_multilevel_plan(settings)
        self.assertEqual(settings, before)
        self.assertEqual(set(plan['plansByLevel']), {'1', '2', '3'})
        self.assertEqual([c.args[0]['station_levels']['workbench'] for c in build.call_args_list], [1, 2, 3])
        self.assertTrue(all(c.args[0]['station_levels']['tech_center'] == 0 for c in build.call_args_list))

    def test_prewarms_union_of_output_levels_plus_only_last_account_pending(self):
        plans = {str(i): {'selected': [recipe(i)], 'skipped': []} for i in (1, 2, 3)}
        plan = {**plans['3'], 'plansByLevel': plans}
        state = {'accounts': {UID: {'stations': {}, 'saleBatches': {
            'pending': {'status': 'pending', 'itemName': 'last_pending', 'quantity': 1, 'expectedRevenue': 100},
            'listed': {'status': 'listed', 'itemName': 'last_listed'}}},
            OTHER: {'stations': {}, 'saleBatches': {'other': {'status': 'pending', 'itemName': 'other_pending'}}}},
            'lastCnuid': UID, 'legacyUnassigned': {'stations': {}, 'saleBatches': {
                'legacy': {'status': 'pending', 'itemName': 'legacy_pending'}}}, 'stations': {}, 'saleBatches': {}}
        def fetch(names, *args, **kwargs):
            return {name: band() for name in names}
        with patch.object(daily_strategy, 'fetch_curves', side_effect=fetch) as curves:
            prepared = daily_strategy.prepare(plan, state)
        requested = {name for c in curves.call_args_list for name in c.args[0]}
        self.assertEqual(requested, {'output1', 'output2', 'output3', 'last_pending'})
        self.assertEqual(set(prepared['plan']['plansByLevel']), {'1', '2', '3'})

    def test_prewarms_due_and_imminent_station_outputs_for_last_account_only(self):
        now = datetime.now(price_trends.CHINA).replace(second=0, microsecond=0)
        plan = {'selected': [recipe(1)], 'skipped': []}
        state = {
            'accounts': {
                UID: {
                    'stations': {
                        'workbench': {'itemName': 'due_ammo', 'nextCollectAt': (now - timedelta(minutes=5)).replace(tzinfo=None).isoformat()},
                        'tech_center': {'itemName': 'soon_scope', 'nextCollectAt': (now + timedelta(minutes=8)).replace(tzinfo=None).isoformat()},
                        'armor_bench': {'itemName': 'later_helmet', 'nextCollectAt': (now + timedelta(hours=4)).replace(tzinfo=None).isoformat()},
                    },
                    'saleBatches': {},
                },
                OTHER: {
                    'stations': {
                        'workbench': {'itemName': 'other_due_ammo', 'nextCollectAt': (now - timedelta(minutes=5)).replace(tzinfo=None).isoformat()},
                    },
                    'saleBatches': {},
                },
            },
            'lastCnuid': UID,
        }
        with patch.object(daily_strategy, 'fetch_curves', side_effect=lambda names, *a, **k: {n: band() for n in names}) as curves:
            prepared = daily_strategy.prepare(plan, state, now)
        requested = {name for c in curves.call_args_list for name in c.args[0]}
        self.assertEqual(requested, {'output1', 'due_ammo', 'soon_scope'})
        self.assertEqual(prepared['dueStations'], ['workbench'])
        self.assertTrue(prepared['gameRequired'])

    def test_entrypoint_prepares_before_any_game_input(self):
        with patch.object(game, '_load_production_state', return_value={'accounts': {}, 'lastCnuid': None}), \
             patch.object(production, 'read_settings', return_value={}), \
             patch.object(production, 'build_multilevel_plan', return_value={'selected': []}, create=True) as build, \
             patch.object(daily_strategy, 'prepare', return_value={'gameRequired': False}), \
             patch.object(automation, 'assert_input_allowed') as input_allowed:
            self.assertFalse(automation.prepare_recent_market(automation.DEFAULTS)['gameRequired'])
        build.assert_called_once()
        input_allowed.assert_not_called()

    def test_manufacturing_cli_prepares_multilevel_before_the_round(self):
        plan = {'selected': [], 'plansByLevel': {'1': {'selected': []}}}
        with tempfile.TemporaryDirectory() as folder, patch.object(production, 'ROOT', Path(folder)), \
             patch.object(production.os, 'chdir'), patch('sys.argv', ['production.py', '--run', '--once']), \
             patch.object(production, 'read_settings', return_value={}), \
             patch.object(production, 'build_plan', return_value={'selected': []}), \
             patch.object(production, 'build_multilevel_plan', return_value=plan) as prepare, \
             patch.object(production, 'run_round', return_value={'state': {}}) as run:
            production.main()
        prepare.assert_called_once()
        run.assert_called_once_with(plan)


class CacheOnlyTests(unittest.TestCase):
    def test_missing_or_stale_cache_never_opens_network_or_writes_cache(self):
        now = datetime.now(price_trends.CHINA)
        stale = {(now - timedelta(hours=i + 2)).strftime('%Y%m%d%H%M'): 100 for i in range(30)}
        with tempfile.TemporaryDirectory() as folder, patch.object(price_trends, 'CURVE_CACHE_PATH', Path(folder) / 'cache.json'), \
             patch.object(price_trends, '_open_browser_session', side_effect=AssertionError('network')) as network:
            price_trends.CURVE_CACHE_PATH.write_text(json.dumps({'items': {'stale': {'prices': stale,
                'objectID': 1, 'fetchedAt': now.isoformat()}}, 'retryAfter': (now + timedelta(hours=1)).isoformat()}))
            raw = price_trends.CURVE_CACHE_PATH.read_bytes()
            self.assertEqual(price_trends.fetch_curves(['missing', 'stale'], price_trends.DEFAULTS, now, allow_network=False), {})
            self.assertEqual(price_trends.CURVE_CACHE_PATH.read_bytes(), raw)
        network.assert_not_called()

    def test_fresh_cache_is_usable_even_during_network_backoff(self):
        now = datetime.now(price_trends.CHINA).replace(second=0, microsecond=0)
        prices = {(now - timedelta(hours=i)).strftime('%Y%m%d%H%M'): 100 for i in range(30)}
        with tempfile.TemporaryDirectory() as folder, patch.object(price_trends, 'CURVE_CACHE_PATH', Path(folder) / 'cache.json'), \
             patch.object(price_trends, '_open_browser_session', side_effect=AssertionError('network')):
            price_trends.CURVE_CACHE_PATH.write_text(json.dumps({'items': {'fresh': {'prices': prices,
                'objectID': 1, 'fetchedAt': now.isoformat()}}, 'retryAfter': (now + timedelta(hours=1)).isoformat()}))
            self.assertIn('fresh', price_trends.fetch_curves(['fresh'], price_trends.DEFAULTS, now, allow_network=False))


class ActiveAccountSalesTests(unittest.TestCase):
    def setUp(self):
        from contextlib import ExitStack
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(folder) / 'state.json'
        self.stack.enter_context(patch.object(game, 'PRODUCTION_STATE_PATH', self.path))
        self.path.write_text(json.dumps({'lastCnuid': OTHER, 'accounts': {
            UID: {'stations': {}, 'saleBatches': {'active': {'status': 'pending', 'itemName': 'active_output',
                'quantity': 1, 'expectedRevenue': 100}}},
            OTHER: {'stations': {}, 'saleBatches': {'other': {'status': 'pending', 'itemName': 'other_output'}}}}}))
        self.prepared = {'gameRequired': True, 'plan': {'selected': []}, 'curves': {}}
        self.stack.enter_context(patch.object(production, 'run_round', return_value={'cnuid': UID,
            'collected': {}, 'warehouseFull': [], 'state': {}}))
        self.sale = self.stack.enter_context(patch.object(automation, 'sell_batch', return_value={'status': 'waiting_price'}))
        self.back = self.stack.enter_context(patch.object(auto_trade, 'return_to_manufacturing'))
        self.fetch = self.stack.enter_context(patch.object(daily_strategy, 'fetch_curves', return_value={}))

    def test_switched_account_missing_cached_curve_skips_without_any_market_navigation(self):
        result = automation.run_cycle(self.prepared)
        self.assertEqual([(s['batchId'], s['status']) for s in result['sales']], [('active', 'history_unavailable')])
        self.sale.assert_not_called()
        self.back.assert_not_called()
        self.assertTrue(all(c.kwargs['allow_network'] is False for c in self.fetch.call_args_list))

    def test_new_account_can_use_fresh_local_curve_without_http(self):
        self.fetch.return_value = {'active_output': band()}
        result = automation.run_cycle(self.prepared)
        self.sale.assert_called_once()
        self.assertEqual(self.sale.call_args.args[0], 'active')
        self.assertEqual(result['sales'][0]['status'], 'waiting_price')

    def test_stale_prepared_curve_is_not_used_to_visit_market(self):
        self.prepared['curves'] = {'active_output': {**band(), 'timestamp': (datetime.now(price_trends.CHINA) - timedelta(hours=2)).isoformat()}}
        result = automation.run_cycle(self.prepared)
        self.assertEqual(result['sales'][0]['status'], 'history_unavailable')
        self.sale.assert_not_called()
        self.back.assert_not_called()

    def test_unprepared_cycle_fails_before_building_market_plan_or_game_input(self):
        with patch.object(production, 'build_plan') as build, patch.object(production, 'run_round') as run:
            with self.assertRaisesRegex(RuntimeError, 'market_not_prepared'):
                automation.run_cycle()
        build.assert_not_called()
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
