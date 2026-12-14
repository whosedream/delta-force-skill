"""Explicit, isolated account evidence for historical input/deadline regressions."""
TEST_UID = '111111111111'
VERIFIED_SAFE = {'safe': True, 'overview': {'success': True, 'cnuid': TEST_UID,
    'stationLevels': {s: 3 for s in ('tech_center', 'workbench', 'pharmacy_station', 'armor_bench')},
    'screenshotPath': 'verified-offline.png', 'ocr': {'items': []}}}
