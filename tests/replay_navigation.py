"""Replay one return to manufacturing with real OCR and no desktop input."""

import argparse
from pathlib import Path
from unittest.mock import patch

from scripts.games import delta_force as game


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('frames', nargs='+', type=Path, help='Screenshots in capture order')
    parser.add_argument('--expect', required=True, choices=['overview', 'unsafe_not_in_lobby', 'pre_lobby_startup'])
    parser.add_argument('--esc', type=int, required=True, choices=[0, 1, 2])
    parser.add_argument('--clicks', type=int, default=0, choices=[0, 1])
    args = parser.parse_args()
    frames = iter(args.frames)

    def capture(title):
        path = next(frames, None)
        if path is None:
            raise ValueError('缺少下一帧，不能验证操作后的页面')
        print(path.name)
        return str(path.resolve(strict=True))

    # At the lobby boundary only verify the next overview. Never run live startup recovery.
    def verify_overview():
        overview = game.check_teqinchu_overview()
        return {'safe': overview['success'], 'overview': overview}

    with patch.object(game, 'take_screenshot', side_effect=capture), \
         patch.object(game, 'press_key', return_value=True) as keys, \
         patch.object(game, 'click', return_value=True) as clicks, \
         patch.object(game, 'check_game_safe_for_automation', side_effect=verify_overview), \
         patch.object(game.time, 'sleep'):
        result = game.ensure_manufacturing()

    outcome = 'overview' if result['safe'] else result['reason']
    actions = [c.args[0] for c in keys.call_args_list]
    print('screens', [s['screen'] for s in result['steps'] if 'screen' in s])
    print('simulated keys', actions, 'simulated clicks', clicks.call_count, 'result', outcome)
    if next(frames, None) is not None:
        raise SystemExit('导航提前结束，存在未使用的截图')
    if outcome != args.expect or actions != ['esc'] * args.esc or clicks.call_count != args.clicks:
        raise SystemExit('导航结果、按键序列或点击次数与预期不符')


if __name__ == '__main__':
    main()
