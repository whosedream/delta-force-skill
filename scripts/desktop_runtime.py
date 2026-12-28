"""Desktop configuration and launcher-to-lobby startup."""

import argparse
import json
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from scripts.app_paths import app_root, is_frozen
from scripts.config import load_config
from scripts.device_activity import assert_input_allowed

DEFAULTS = {
    "launcher_path": "", "game_root": "", "auto_start": False,
    "wait_seconds": 240, "width": 1920, "height": 1080,
}


def detect_game_paths():
    """Best-effort read-only scan for installed Delta Force launcher and game root."""
    launcher_found = ""
    game_root_found = ""
    client_rel = Path("DeltaForce") / "Binaries" / "Win64" / "DeltaForceClient-Win64-Shipping.exe"

    def _check_game_root(candidate: Path) -> str:
        try:
            if (candidate / client_rel).is_file():
                return str(candidate)
        except OSError:
            pass
        return ""

    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                exe = proc.info.get("exe") or ""
                if not exe:
                    continue
                exe_path = Path(exe)
                if not launcher_found and name in ("delta_force_launcher.exe", "wegame.exe") and exe_path.is_file():
                    launcher_found = str(exe_path)
                    sibling = exe_path.parent.parent / "Delta Force"
                    if not game_root_found:
                        game_root_found = _check_game_root(sibling)
                elif not game_root_found and name == "deltaforceclient-win64-shipping.exe":
                    # .../Delta Force/DeltaForce/Binaries/Win64/DeltaForceClient-Win64-Shipping.exe
                    if len(exe_path.parents) >= 4:
                        game_root_found = _check_game_root(exe_path.parents[3])
            except Exception:
                continue
    except Exception:
        pass

    drives = [f"{letter}:\\" for letter in "CDEFGH" if Path(f"{letter}:\\").exists()]
    launcher_candidates = []
    root_candidates = []
    for drive in drives:
        base = Path(drive)
        launcher_candidates.extend([
            base / "Delta Force" / "launcher" / "delta_force_launcher.exe",
            base / "Program Files" / "Delta Force" / "launcher" / "delta_force_launcher.exe",
            base / "Program Files (x86)" / "Delta Force" / "launcher" / "delta_force_launcher.exe",
            base / "Program Files (x86)" / "WeGame" / "wegame.exe",
            base / "Program Files" / "WeGame" / "wegame.exe",
            base / "WeGame" / "wegame.exe",
        ])
        root_candidates.extend([
            base / "Delta Force" / "Delta Force",
            base / "Delta Force",
            base / "Program Files" / "Delta Force" / "Delta Force",
            base / "Program Files (x86)" / "Delta Force" / "Delta Force",
            base / "WeGameApps" / "rail_apps" / "三角洲行动(2001918)",
        ])
        wegame_apps = base / "WeGameApps" / "rail_apps"
        try:
            if wegame_apps.is_dir():
                for child in wegame_apps.iterdir():
                    if child.is_dir() and ("三角洲" in child.name or "delta" in child.name.lower()):
                        root_candidates.append(child)
        except OSError:
            pass

    if not launcher_found:
        for cand in launcher_candidates:
            try:
                if cand.is_file():
                    launcher_found = str(cand)
                    break
            except OSError:
                continue
    if not game_root_found:
        for cand in root_candidates:
            found = _check_game_root(cand)
            if found:
                game_root_found = found
                break
    return {"launcher_path": launcher_found, "game_root": game_root_found}


def _runtime_root() -> Path:
    return app_root() if is_frozen() else Path(__file__).resolve().parent.parent


@contextmanager
def operation_lock():
    """One input-producing worker per project, including separate control panels."""
    import msvcrt
    path = _runtime_root() / "logs" / "desktop.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("已有任务正在使用游戏，请等待其结束再操作。") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def settings():
    return {**DEFAULTS, **load_config().get("desktop", {})}


def validate_paths(options):
    launcher = Path(options["launcher_path"])
    game_root = Path(options["game_root"])
    if not launcher.is_file() or launcher.suffix.lower() != ".exe":
        raise ValueError("请选择实际存在的官方启动器或 WeGame .exe 文件。")
    client = game_root / "DeltaForce" / "Binaries" / "Win64" / "DeltaForceClient-Win64-Shipping.exe"
    if not client.is_file():
        raise ValueError("游戏目录不正确：应选择包含 DeltaForce 文件夹的目录。")
    if not 30 <= int(options["wait_seconds"]) <= 900:
        raise ValueError("启动等待时间应为 30–900 秒。")
    if int(options["width"]) <= 0 or int(options["height"]) <= 0:
        raise ValueError("游戏画面宽高必须为正整数。")
    return launcher, client


def check_environment():
    import ctypes
    from scripts.games import delta_force as game
    from scripts.window import get_window_info

    options = settings()
    launcher, client = validate_paths(options)
    window = get_window_info(game.WINDOW_TITLE)
    return {"launcher": str(launcher), "client": str(client),
            "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()),
            "gameWindow": window,
            "expectedSize": [options["width"], options["height"]]}


def check_game_size():
    from scripts.game_backend import current_backend
    backend = current_backend()
    if backend is not None:
        return backend.check_game_size()
    import win32api
    import win32con
    import win32gui
    from scripts.window import activate_window, get_window_info

    options = settings()
    if not activate_window("三角洲行动"):
        raise RuntimeError("游戏窗口无法恢复或激活，请先恢复游戏窗口。")
    window = get_window_info("三角洲行动")
    if not window:
        raise RuntimeError("未找到游戏窗口。")
    actual = (window["width"], window["height"])
    expected = (int(options["width"]), int(options["height"]))
    if actual != expected:
        hwnd = window["hwnd"]
        if not win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE) & win32con.WS_CAPTION:
            raise RuntimeError(f"游戏客户区为 {actual}，配置为 {expected}；全屏模式无法调整窗口，请改为窗口模式。")
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = expected[0] + (right - left - actual[0])
        height = expected[1] + (bottom - top - actual[1])
        monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd))["Work"]
        x1, y1, x2, y2 = monitor
        if width > x2 - x1 or height > y2 - y1:
            raise RuntimeError(f"配置的窗口 {expected} 超出当前桌面工作区 {x2-x1}×{y2-y1}，请在助手里调小画面尺寸。")
        assert_input_allowed()
        win32gui.SetWindowPos(hwnd, 0, x1 + (x2-x1-width)//2, y1 + (y2-y1-height)//2,
                              width, height, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        time.sleep(0.5)
        window = get_window_info("三角洲行动")
        if (window["width"], window["height"]) != expected:
            raise RuntimeError(f"游戏未接受窗口尺寸 {expected}，停止后续点击。")
        print(f"已自动调整游戏客户区：{actual} → {expected}。", flush=True)
    return window


def ensure_game():
    assert_input_allowed()
    started = time.monotonic()
    window_seen_at = None
    from scripts.games import delta_force as game
    from scripts.games import wegame_delta_force as launcher_ui
    from scripts.rapidocr_reader import read_rapidocr_items
    from scripts.screenshot import ScreenshotNotReadyError
    from scripts.window import activate_window, get_window_info

    options = settings()
    executable, _ = validate_paths(options)
    if get_window_info(game.WINDOW_TITLE):
        print("游戏已运行，检查大厅状态。", flush=True)
    else:
        from scripts.game_backend import current_backend
        _backend = current_backend()
        hwnd = (_backend.find_launcher_window(executable.name)
                if _backend is not None
                else launcher_ui._find_visible_window_by_process_name(executable.name))
        if not hwnd:
            assert_input_allowed()
            if _backend is not None:
                _backend.launch_process(str(executable), str(executable.parent))
            else:
                subprocess.Popen([str(executable)], cwd=str(executable.parent))
            print("已打开启动器；等待开始游戏按钮。登录失效时请手动登录。", flush=True)
        else:
            print(f"使用现有启动器窗口 {hwnd}；恢复到前台后识别开始按钮。", flush=True)

    deadline = time.monotonic() + int(options["wait_seconds"])
    diagnostic_path = _runtime_root() / "logs" / "startup" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    diagnostic_path.mkdir(parents=True, exist_ok=True)
    next_report = 0
    last_state = "等待启动器窗口"
    launch_clicked = False
    launch_click_attempts = 0
    last_launch_click_at = 0.0
    stuck_running_since = None
    entry_clicked = False
    card_switch_attempts = 0
    mode_play_attempts = 0
    last_mode_play_at = 0.0
    reconnect_clicked = False
    popup_attempts_by_signature = {}
    total_popup_dismissals = 0
    last_popup_signature = None

    def guard_popup(image, texts):
        nonlocal total_popup_dismissals, last_popup_signature
        signature = tuple(sorted(re.sub(r'\s+', '', text).casefold() for text in texts))
        if signature != last_popup_signature:
            popup_attempts_by_signature[signature] = 0
        popup_attempts_by_signature[signature] += 1
        total_popup_dismissals += 1
        if popup_attempts_by_signature[signature] > 2 or total_popup_dismissals > 8:
            image.save(diagnostic_path / 'popup_stalled.png')
            raise RuntimeError('启动/活动弹窗连续尝试后未关闭，停止重复操作以防误触')
        last_popup_signature = signature

    def stop_mode_select(result):
        source = result.get('screenshotPath') or game.take_screenshot(game.WINDOW_TITLE)
        game._load_screenshot(source).save(diagnostic_path / 'mode_select_stalled.png')
        raise RuntimeError('模式选择未能进入烽火地带大厅，已停止重复点击')

    while time.monotonic() < deadline:
        assert_input_allowed()
        from scripts.round_runtime import require_transaction
        require_transaction()
        report_due = time.monotonic() >= next_report
        from scripts.game_backend import current_backend
        _backend = current_backend()
        _visible = _backend.visible_windows() if _backend is not None else launcher_ui._visible_windows()
        if any(window["title"] == "安全功能提示" for window in _visible):
            raise RuntimeError("游戏出现安全功能提示，请手动查看并处理；自动操作已停止。")
        if get_window_info(game.WINDOW_TITLE):
            if window_seen_at is None:
                window_seen_at = time.monotonic()
            if not activate_window(game.WINDOW_TITLE):
                if report_due:
                    last_state = "游戏窗口已出现，等待恢复到前台"
                    print(last_state, flush=True)
                    next_report = time.monotonic() + 15
                time.sleep(3)
                continue
            # Mode changes can recreate the window at half the desktop size.
            check_game_size()
            try:
                result = game.enter_game_by_tab_prompt(popup_guard=guard_popup)
            except ScreenshotNotReadyError as exc:
                last_state = str(exc)
                print(last_state, flush=True)
                time.sleep(3)
                continue
            if result["success"]:
                print("已核实进入游戏大厅。", flush=True)
                timings = {'waitForWindow': round(window_seen_at - started, 2),
                           'windowToLobby': round(time.monotonic() - window_seen_at, 2)}
                print('启动阶段耗时：' + json.dumps(timings), flush=True)
                return {"success": True, "launched": launch_clicked, "enteredLobby": True, 'timingsSeconds': timings}
            texts = result.get("ocrTexts", result.get("afterOcrTexts", []))
            if any('与三角洲行动网络断开' in text for text in texts):
                if reconnect_clicked:
                    raise RuntimeError('游戏重连后仍然断开，停止本轮；请检查游戏连接。')
                selected = game.click_text_by_ocr('确认重连', capture_after=False)
                if not selected.get('clicked'):
                    raise RuntimeError('游戏网络断开且无法确认重连按钮，停止本轮。')
                reconnect_clicked = True
                print('游戏网络断开，已确认重连一次；继续验证大厅。', flush=True)
                time.sleep(3)
                continue
            if report_due:
                last_state = f"游戏加载/登录页面：{result.get('reason', '等待大厅')}；识别文字：{texts}"
                print(last_state, flush=True)
                next_report = time.monotonic() + 15
            if result.get('ocrItems') and result.get('imageSize'):
                mode_action = game.inspect_mode_select(result['ocrItems'], tuple(result['imageSize']))
                if mode_action:
                    if mode_play_attempts >= 2 and time.monotonic() - last_mode_play_at >= 15:
                        stop_mode_select(result)
                    if mode_action['state'] == 'switch_card':
                        if card_switch_attempts >= 3:
                            stop_mode_select(result)
                        x, y = mode_action['click']
                        if not game.click(x, y, game.WINDOW_TITLE, background=False):
                            raise RuntimeError('无法切换至烽火地带模式。')
                        card_switch_attempts += 1
                        print('当前选中非烽火地带，已点击切换至烽火地带卡片。', flush=True)
                        time.sleep(.6)
                        continue
                    if mode_action['state'] == 'ready_to_play' and (mode_play_attempts == 0 or (
                            mode_play_attempts == 1 and time.monotonic() - last_mode_play_at >= 10)):
                        x, y = mode_action['click']
                        if not game.click(x, y, game.WINDOW_TITLE, background=False):
                            raise RuntimeError('无法进入烽火地带模式。')
                        mode_play_attempts += 1
                        last_mode_play_at = time.monotonic()
                        print('已选择烽火地带，等待大厅。', flush=True)
                        time.sleep(.5)
                        continue
            elif not result.get('ocrItems') and not mode_play_attempts \
                    and any("烽火地带" in text for text in texts) and any("前往游玩" in text for text in texts):
                # Loading can stay black after this click. The main loop owns
                # the next observation and verifies the lobby before success.
                selected = game.click_text_by_ocr("前往游玩", capture_after=False)
                if not selected.get("clicked"):
                    if selected.get("found") is False:
                        last_state = "模式选择页面正在转场，尚未点击；等待按钮重新可见。"
                        print(last_state, flush=True)
                        time.sleep(3)
                        continue
                    raise RuntimeError("无法进入烽火地带模式。")
                mode_play_attempts += 1
                last_mode_play_at = time.monotonic()
                print("已选择烽火地带，等待大厅。", flush=True)
                time.sleep(.5)
                continue
            if result.get('reason') in ('promotion_dismissed', 'intro_skipped', 'popup_escaped', 'popup_closed', 'base_pause_dismissed') or result.get('key') == 'tab':
                time.sleep(.25)
                continue
        elif launch_click_attempts < 2 and (
            not launch_click_attempts or time.monotonic() - last_launch_click_at >= 20
        ):
            hwnd = (_backend.find_launcher_window(executable.name)
                    if _backend is not None
                    else launcher_ui._find_visible_window_by_process_name(executable.name))
            if hwnd:
                image, _ = (_backend.capture_launcher_hwnd(hwnd)
                            if _backend is not None
                            else launcher_ui._capture_hwnd(hwnd))
                if image is not None:
                    items = read_rapidocr_items(image)["items"]
                    texts = [item["text"] for item in items]
                    if report_due:
                        image.save(diagnostic_path / "launcher.png")
                        last_state = f"启动器窗口 {hwnd}，画面 {image.size}，识别文字：{texts}"
                        (diagnostic_path / "launcher.txt").write_text(last_state, encoding="utf-8")
                        print(last_state, flush=True)
                        next_report = time.monotonic() + 15
                    if any(marker in text for text in texts for marker in (
                        "扫码登录", "请输入密码", "请输入QQ密码", "请输入QQ账号", "密码登录", "二维码登录"
                    )):
                        raise RuntimeError("启动器需要登录，请手动完成登录后重新启动任务。")
                    matches = [item for item in items if item["text"].strip() in ("开始游戏", "启动", "进入游戏")]
                    if len(matches) == 1:
                        stuck_running_since = None
                        box = matches[0]["box"]
                        clicked = (_backend.click_launcher_client(hwnd, int(box["x"]), int(box["y"]))
                                   if _backend is not None
                                   else launcher_ui._click_hwnd_client(hwnd, int(box["x"]), int(box["y"])))
                        if not clicked:
                            raise RuntimeError("无法点击启动按钮，请检查启动器和脚本权限。")
                        launch_clicked = True
                        launch_click_attempts += 1
                        last_launch_click_at = time.monotonic()
                        print(f"已点击开始游戏（{launch_click_attempts}/2）；等待加载并进入大厅。", flush=True)
                    elif not launch_click_attempts and any("游戏运行中" in text for text in texts):
                        client_running = False
                        if _backend is None:
                            try:
                                import psutil
                                client_running = any(
                                    (p.info.get("name") or "").lower() == "deltaforceclient-win64-shipping.exe"
                                    for p in psutil.process_iter(["name"])
                                )
                            except Exception:
                                client_running = True
                        if client_running:
                            stuck_running_since = None
                        else:
                            if stuck_running_since is None:
                                stuck_running_since = time.monotonic()
                            elif time.monotonic() - stuck_running_since >= 30:
                                raise RuntimeError(
                                    "启动器持续显示「游戏运行中」但未检测到游戏进程，请手动重启启动器后再试。"
                                )
                    elif not entry_clicked and executable.name.lower() == "wegame.exe":
                        entries = [item for item in items if item["text"].strip() == "三角洲行动"]
                        if len(entries) == 1:
                            box = entries[0]["box"]
                            clicked = (_backend.click_launcher_client(hwnd, int(box["x"]), int(box["y"]))
                                       if _backend is not None
                                       else launcher_ui._click_hwnd_client(hwnd, int(box["x"]), int(box["y"])))
                            if not clicked:
                                raise RuntimeError("无法打开 WeGame 中的三角洲页面。")
                            entry_clicked = True
        time.sleep(3)
    raise TimeoutError(f"启动等待超时：{last_state}。诊断记录：{diagnostic_path}；不会重复点击启动。")


def close_game():
    """Request a normal exit only from a verified base, never terminate a process."""
    import psutil
    import win32con
    import win32gui
    import win32process
    from scripts import round_runtime
    from scripts.games import delta_force as game
    from scripts.window import get_window_handle

    assert_input_allowed()
    hwnd = get_window_handle(game.WINDOW_TITLE)
    if not hwnd:
        if round_runtime.current is not None:
            return round_runtime.current.missing_game_window()
        return {"closed": True, "alreadyClosed": True}
    check_game_size()
    if not game.ensure_manufacturing()['safe']:
        return {'closed': False, 'reason': 'unsafe_not_in_lobby'}
    from scripts.game_backend import current_backend
    backend = current_backend()
    if backend is not None:
        return backend.post_wm_close(hwnd)
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    process = psutil.Process(pid)
    assert_input_allowed()
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    wait_seconds = 30
    if round_runtime.current is not None and round_runtime.current.close_deadline is not None:
        wait_seconds = max(0, min(30, round_runtime.current.close_deadline - time.monotonic()))
    try:
        process.wait(timeout=wait_seconds)
    except psutil.TimeoutExpired as exc:
        raise RuntimeError("游戏未响应正常退出请求，仍在运行；请检查退出提示。未强制终止。") from exc
    return {"closed": True, "pid": pid}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "launch", "close"))
    args = parser.parse_args()
    result = {"check": check_environment, "launch": ensure_game, "close": close_game}[args.action]()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    with operation_lock():
        main()
