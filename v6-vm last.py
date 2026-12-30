import cv2
import numpy as np
import pyautogui
import time
import random
import os
import json
import math
import traceback
import subprocess
from mss import mss
from pynput import keyboard

pyautogui.PAUSE = 0  # default is 0.1 s of sleep after every key press/release

# ─── Load config ────────────────────────────────────────────────────────────
_cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
with open(_cfg_path, "r", encoding="utf-8") as _f:
    _cfg = json.load(_f)

WORLD_NAMES = (_cfg["world1"], _cfg["world2"])
world_index = 0

_roi_cfg = _cfg["roi"]
roi_strike = _roi_cfg["strike"]
roi_kutu   = _roi_cfg["box"]
roi_balik  = _roi_cfg["fish"]
roi_land   = _roi_cfg["land"]
roi_net    = _roi_cfg["net"]
roi_take   = _roi_cfg["take"]
roi_world  = _roi_cfg["world"]

_rec = _cfg["recovery"]
NO_STRIKE_TIMEOUT   = _rec["no_strike_timeout_seconds"]
ENTER_WORLD_CLICK   = (_rec["enter_world_click"]["x"],   _rec["enter_world_click"]["y"])
WORLD_CONFIRM_CLICK = (_rec["world_confirm_click"]["x"], _rec["world_confirm_click"]["y"])
EMPTY_AREA_CLICK    = (_rec["empty_area_click"]["x"],    _rec["empty_area_click"]["y"])

_err = _cfg["error_margin"]
ERROR_MARGIN_NORMAL = _err["normal_fish"]
ERROR_MARGIN_GREEN  = _err["green_fish"]

_off = _cfg["offsets"]
BOX_CENTER_OFFSET  = 0  # measured on VM recordings, config value (used by v5) was ~15 px too far right
FISH_CENTER_OFFSET = _off["fish_center"]
# ────────────────────────────────────────────────────────────────────────────

yem_atma_noktasi = None

# ─── Kontrol hissi ayarları (saniye cinsinden, FPS'ten bağımsız) ────────────
SMOOTH_TAU      = 0.05   # balık konumu yumuşatma; büyüdükçe daha yumuşak ama gecikmeli
LEAD_TIME       = 0.08   # balığın ne kadar ilerisi hedeflenecek
MAX_LEAD_PX     = 50
VELOCITY_WINDOW = 0.08   # hız bu süre üzerinden ölçülür
FISH_LOST_HOLD  = 0.20   # balık kaybolursa son yön bu kadar korunur
STOP_RATIO      = 0.5    # tuş, hata payının bu oranına inince bırakılır
MIN_KEY_HOLD    = 0.08   # yön değişmeden önce en kısa basılı tutma

morph_kernel  = np.ones((3, 3), np.uint8)
templates = {}


def set_target_key(key):
    global yem_atma_noktasi
    try:
        if key.char == 'y':
            x, y = pyautogui.position()
            yem_atma_noktasi = (int(x), int(y))
            return False
    except AttributeError:
        pass


def guvenli_tikla(x, y):
    sapma_x = x + random.randint(-8, 8)
    sapma_y = y + random.randint(-6, 6)
    pyautogui.moveTo(sapma_x, sapma_y, duration=random.uniform(0.08, 0.14))
    time.sleep(0.05)  # PAUSE=0 iken oyunun imleci görmesi için
    pyautogui.mouseDown()
    time.sleep(random.uniform(0.08, 0.15))
    pyautogui.mouseUp()


def insansi_tus(key):
    """Human-like key press with random delays between keydown and keyup."""
    pyautogui.keyDown(key)
    time.sleep(random.uniform(0.06, 0.14))
    pyautogui.keyUp(key)
    time.sleep(random.uniform(0.05, 0.12))


def insansi_yaz(text):
    for char in text:
        pyautogui.keyDown(char)
        time.sleep(random.uniform(0.04, 0.10))
        pyautogui.keyUp(char)
        time.sleep(random.uniform(0.07, 0.18))


def find_image(img, template, threshold=0.65):
    if template is None or img is None:
        return None
    img_h, img_w = img.shape[:2]
    tpl_h, tpl_w = template.shape[:2]
    if tpl_h > img_h or tpl_w > img_w:
        return None
    res = cv2.matchTemplate(img, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val >= threshold:
        return max_loc
    return None


def get_initial_box_dimensions(hsv_img, lower_color, upper_color):
    mask = cv2.inRange(hsv_img, lower_color, upper_color)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, morph_kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        contours = sorted(contours, key=cv2.contourArea, reverse=True)
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            if w > 30:
                return w
    return 80


def get_fixed_box_center(hsv_img, lower_color, upper_color, fixed_w):
    mask = cv2.inRange(hsv_img, lower_color, upper_color)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, morph_kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        contours = sorted(contours, key=cv2.contourArea, reverse=True)
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            if w > 30:
                return x + (fixed_w // 2) + BOX_CENTER_OFFSET
    return None


def get_fish_center(hsv_img, last_x):
    dark_lower = np.array([95, 100, 20])
    dark_upper = np.array([125, 255, 130])
    mask_navy  = cv2.inRange(hsv_img, dark_lower, dark_upper)

    red_lower1 = np.array([0,   220, 110])
    red_upper1 = np.array([5,   255, 170])
    red_lower2 = np.array([174, 220, 110])
    red_upper2 = np.array([180, 255, 170])
    mask_red   = cv2.bitwise_or(
        cv2.inRange(hsv_img, red_lower1, red_upper1),
        cv2.inRange(hsv_img, red_lower2, red_upper2)
    )

    mask = cv2.bitwise_or(mask_navy, mask_red)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, morph_kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    center_x = None
    if contours:
        valid_c = [c for c in contours if cv2.contourArea(c) > 5]
        if valid_c:
            valid_c = sorted(valid_c, key=cv2.contourArea, reverse=True)
            x, _, w, _ = cv2.boundingRect(valid_c[0])
            center_x = x + (w // 2)
    return center_x, mask


GREEN_FISH_LOWER = np.array([19, 230, 2])
GREEN_FISH_UPPER = np.array([23, 234, 6])
GREEN_FISH_MIN_PIXELS = 15
GREEN_FISH_WIDTH = 54
GREEN_FISH_MIN_BLOB = 5
GREEN_FISH_FULL_MIN = 48


def get_green_fish_center_color(bgr_img, last_x, box_x):
    mask = cv2.inRange(bgr_img, GREEN_FISH_LOWER, GREEN_FISH_UPPER)
    # Drop tiny specks (arrow edges can match the color), they would be read as fish ends
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    big = np.flatnonzero(stats[:, cv2.CC_STAT_AREA] >= GREEN_FISH_MIN_BLOB)
    _, xs = np.nonzero(np.isin(labels, big[big != 0]))
    if len(xs) < GREEN_FISH_MIN_PIXELS:
        return None
    left, right = int(xs.min()), int(xs.max())
    current_x = (left + right) // 2

    # Wider than the fish: something else matched the color, skip this frame
    if right - left + 1 > GREEN_FISH_WIDTH + 8:
        return None

    # Only one end can be under an arrow: the one on the same side of the box as the fish
    ref_x = box_x if box_x is not None else last_x
    if right - left + 1 < GREEN_FISH_FULL_MIN and ref_x is not None:
        half = GREEN_FISH_WIDTH // 2
        from_left, from_right = left + half, right - half
        if last_x is not None and abs(current_x - ref_x) < 15:
            # Near the box center the side test flips between frames: stay near the last position
            current_x = min((from_left, from_right), key=lambda c: abs(c - last_x))
        else:
            current_x = from_left if current_x > ref_x else from_right

    return current_x


def recovery_mode(sct):
    global world_index
    world_name = WORLD_NAMES[world_index]
    world_index = 1 - world_index

    print("[RECOVERY] World screen detected, starting recovery sequence...")
    time.sleep(random.uniform(0.8, 1.2))

    guvenli_tikla(*ENTER_WORLD_CLICK)
    time.sleep(random.uniform(0.8, 1.2))
    guvenli_tikla(*ENTER_WORLD_CLICK)
    time.sleep(random.uniform(0.5, 0.9))

    insansi_yaz(world_name)
    time.sleep(random.uniform(3.0, 4.0))

    guvenli_tikla(*WORLD_CONFIRM_CLICK)
    print(f"[RECOVERY] World name '{world_name}' typed, waiting 5 seconds...")
    time.sleep(5.0)

    wait_time = random.uniform(10.0, 12.0)
    print(f"[RECOVERY] Entered world, waiting {wait_time:.1f} seconds...")
    time.sleep(wait_time)

    print("[RECOVERY] Pressing C for last position...")
    insansi_tus('c')
    time.sleep(random.uniform(0.3, 0.8))

    print("[RECOVERY] Recovery complete.")


def launch_and_recover():
    print("\n[SYSTEM] Launching Pixel Worlds via Steam...")
    try:
        os.startfile("steam://rungameid/636040")
    except FileNotFoundError:
        print("[ERROR] Steam protocol could not be launched!")
        raise SystemExit("Steam launch error.")
    except AttributeError:
        subprocess.Popen(["steam://rungameid/636040"])

    print("[SYSTEM] Waiting 20 seconds for the game to open...")
    time.sleep(20.0)

    print("[RECOVERY] Clearing overlays with ESC presses...")
    for _ in range(6):
        pyautogui.keyDown('esc')
        time.sleep(random.uniform(0.04, 0.10))
        pyautogui.keyUp('esc')
        time.sleep(random.uniform(0.40, 0.50))

    guvenli_tikla(*EMPTY_AREA_CLICK)
    time.sleep(random.uniform(0.8, 1.2))
    guvenli_tikla(*EMPTY_AREA_CLICK)
    time.sleep(random.uniform(0.8, 1.2))

    print("[RECOVERY] Waiting 10 seconds for scan simulation...")
    time.sleep(10.0)

    recovery_mode(None)


class SingleShot:
    """Takes one screenshot per loop (when the net region is read) and cuts every region from it."""
    def __init__(self, sct):
        self.sct = sct
        self.full = None
        parts = (roi_net, roi_take, roi_land, roi_kutu, roi_balik)
        top, left = min(r["top"] for r in parts), min(r["left"] for r in parts)
        self.area = {"top": top, "left": left,
                     "width": max(r["left"] + r["width"] for r in parts) - left,
                     "height": max(r["top"] + r["height"] for r in parts) - top}

    def grab(self, region):
        if region is roi_net or self.full is None:
            self.full = np.array(self.sct.grab(self.area))
        y, x = region["top"] - self.area["top"], region["left"] - self.area["left"]
        return self.full[y:y + region["height"], x:x + region["width"]]


def play_minigame(sct, fixed_box_w):
    sct = SingleShot(sct)
    box_lower = np.array([40, 100, 100])
    box_upper = np.array([80, 255, 255])

    active_key      = None
    key_press_time  = 0
    last_fish_local = None
    fish_history    = []
    loss_counter    = 0
    smooth_x        = None
    last_seen_time  = None
    target_dir      = None
    net_pending     = False
    w_press_time    = None
    box_lost_start = None

    while True:
        img_net_raw = np.array(sct.grab(roi_net))
        img_net     = cv2.cvtColor(img_net_raw, cv2.COLOR_BGRA2BGR)

        if find_image(img_net, templates.get("net"), threshold=0.55):
            net_pending = True
        else:
            net_pending = False

        if w_press_time is not None:
            img_take_raw = np.array(sct.grab(roi_take))
            img_take     = cv2.cvtColor(img_take_raw, cv2.COLOR_BGRA2BGR)
            if find_image(img_take, templates.get("take"), threshold=0.60):
                if active_key:
                    pyautogui.keyUp(active_key)
                return "landed"
            if time.time() - w_press_time > 3.0:
                w_press_time = None

        img_land_raw = np.array(sct.grab(roi_land))
        img_land     = cv2.cvtColor(img_land_raw, cv2.COLOR_BGRA2BGR)
        if find_image(img_land, templates.get("fish_lost"), threshold=0.70):
            if active_key:
                pyautogui.keyUp(active_key)
            return "lost"

        img_kutu_raw = np.array(sct.grab(roi_kutu))
        bgr_kutu     = cv2.cvtColor(img_kutu_raw, cv2.COLOR_BGRA2BGR)
        hsv_kutu     = cv2.cvtColor(bgr_kutu, cv2.COLOR_BGR2HSV)

        img_balik_raw = np.array(sct.grab(roi_balik))
        bgr_balik     = cv2.cvtColor(img_balik_raw, cv2.COLOR_BGRA2BGR)
        hsv_balik     = cv2.cvtColor(bgr_balik, cv2.COLOR_BGR2HSV)

        box_center_local  = get_fixed_box_center(hsv_kutu, box_lower, box_upper, fixed_box_w)
        fish_center_local, _ = get_fish_center(hsv_balik, last_fish_local)
        green_active      = False

        if fish_center_local is None:
            fish_center_local = get_green_fish_center_color(
                bgr_balik,
                last_fish_local,
                None if box_center_local is None
                else box_center_local + roi_kutu["left"] - roi_balik["left"]
            )
            green_active = True

        if box_center_local is None:
            if box_lost_start is None:
                box_lost_start = time.time()
            limit = 6 if w_press_time is not None else 6
            if time.time() - box_lost_start > limit:
                break
        else:
            box_lost_start = None
            loss_counter = 0

        box_global  = box_center_local  + roi_kutu["left"]  if box_center_local  is not None else None
        fish_global = fish_center_local + roi_balik["left"] if fish_center_local is not None else None

        if fish_center_local is not None:
            now = time.perf_counter()
            if smooth_x is None:
                smooth_x = float(fish_global)
            else:
                alpha = 1.0 - math.exp(-(now - last_seen_time) / SMOOTH_TAU)
                smooth_x += alpha * (fish_global - smooth_x)
            last_seen_time  = now
            last_fish_local = int(round(smooth_x)) - roi_balik["left"]

            fish_history.append((now, smooth_x))
            while len(fish_history) > 2 and now - fish_history[0][0] > VELOCITY_WINDOW:
                fish_history.pop(0)

            t0, x0 = fish_history[0]
            velocity = (smooth_x - x0) / (now - t0) if now > t0 else 0.0  # px/s
            lead_px  = max(min(velocity * LEAD_TIME, MAX_LEAD_PX), -MAX_LEAD_PX)
            target_x = smooth_x + lead_px

            if box_global is not None:
                error      = target_x - box_global
                error_margin = ERROR_MARGIN_GREEN if green_active else ERROR_MARGIN_NORMAL

                stop_margin = error_margin * STOP_RATIO
                if error < -error_margin:
                    target_dir = 'a'
                elif error > error_margin:
                    target_dir = 'd'
                elif target_dir == 'a' and error < -stop_margin:
                    pass
                elif target_dir == 'd' and error > stop_margin:
                    pass
                else:
                    target_dir = None
            else:
                target_dir = None
        elif last_seen_time is None or time.perf_counter() - last_seen_time > FISH_LOST_HOLD:
            target_dir = None
            smooth_x   = None
            fish_history.clear()

        # Net + hata payı kontrolü: net görünüyor ve balık kutunun içindeyse w bas
        if net_pending and w_press_time is None and box_global is not None and fish_global is not None:
            error_for_net = fish_global - box_global
            if abs(error_for_net) <= ERROR_MARGIN_GREEN:
                if active_key:
                    pyautogui.keyUp(active_key)
                    active_key = None
                time.sleep(random.uniform(0.05, 0.10))
                pyautogui.keyDown('w')
                time.sleep(random.uniform(0.04, 0.10))
                pyautogui.keyUp('w')
                w_press_time = time.time()

        wanted_dir = target_dir
        if active_key and wanted_dir != active_key and time.time() - key_press_time < MIN_KEY_HOLD:
            wanted_dir = active_key

        if wanted_dir:
            if active_key != wanted_dir:
                if active_key:
                    pyautogui.keyUp(active_key)
                    time.sleep(random.uniform(0.03, 0.09))
                pyautogui.keyDown(wanted_dir)
                active_key     = wanted_dir
                key_press_time = time.time()
            else:
                hold_limit = random.uniform(0.4, 0.65) if green_active else random.uniform(1.8, 2.5)
                if time.time() - key_press_time > hold_limit:
                    pyautogui.keyUp(active_key)
                    wait = random.uniform(0.03, 0.08) if green_active else random.uniform(0.01, 0.05)
                    time.sleep(wait)
                    pyautogui.keyDown(active_key)
                    key_press_time = time.time()
        else:
            if active_key:
                pyautogui.keyUp(active_key)
                active_key = None

    if active_key:
        pyautogui.keyUp(active_key)
    return False


NO_TAKE_TIMEOUT = 240


def restart_game():
    print("\n[CRITICAL] Stuck detected!")
    print("[CRITICAL] Closing Pixel Worlds...")
    os.system("taskkill /f /im PixelWorlds.exe")
    print("[CRITICAL] Waiting 10 seconds before relaunch...")
    time.sleep(10.0)
    
    launch_and_recover()


def save_stats(duration_seconds, lures_used, fish_caught):
    try:
        duration_min = int(duration_seconds // 60)
        duration_sec = int(duration_seconds % 60)
        timestamp    = time.strftime("%Y-%m-%d %H:%M:%S")
        filename     = time.strftime("fishbot_stats_%Y%m%d_%H%M%S.txt")
        script_dir   = os.path.dirname(os.path.abspath(__file__))
        filepath     = os.path.join(script_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write("=== FishBot V7 Statistics Report ===\n")
            f.write(f"Date/Time     : {timestamp}\n")
            f.write(f"Runtime       : {duration_min} min {duration_sec} sec\n")
            f.write(f"Lures Used    : {lures_used}\n")
            f.write(f"Fish Caught   : {fish_caught}\n")
        print(f"\n[STATS] Saved: {filename}")
    except Exception as e:
        print(f"\n[ERROR] Could not save stats: {e}")


def main():
    global s_yem, s_tutulan

    image_files = {
        "strike":    'strike.png',
        "take":      'take.png',
        "stolen":    'stolen.png',
        "net":       'net.png',
        "fish_lost": 'fish_lost.png',
        "world":     'world.png'
    }
    global templates

    for key, fname in image_files.items():
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)
        if os.path.exists(path):
            templates[key] = cv2.imread(path)
        else:
            print(f"WARNING: {fname} not found!")

    while True:
        try:
            lure_limit = int(input("How many lures do you want to use? "))
            if lure_limit > 0:
                break
            print("Please enter a number greater than 0.")
        except ValueError:
            print("Please enter a valid number.")

    global yem_atma_noktasi
    print("\nMove your mouse to the lure casting point and wait...")
    for i in range(10, 0, -1):
        print(f"{i}...")
        time.sleep(1)
    x, y = pyautogui.position()
    yem_atma_noktasi = (int(x), int(y))
    print(f"Casting point: {yem_atma_noktasi}")

    print("\nSystem Active (V7 - Auto-recovery enabled).")
    time.sleep(1)

    box_lower = np.array([40, 100, 100])
    box_upper = np.array([80, 255, 255])

    s_yem     = 0
    s_tutulan = 0
    world_miss_counter = 0
    world_seen_counter = 0

    with mss() as sct:
        print(f"System running. Target: {lure_limit} lures.")
        last_take_time = time.time()
        while True:
            if s_yem >= lure_limit:
                print(f"\n[DONE] Reached {lure_limit} lure limit. Closing game...")
                os.system("taskkill /f /im PixelWorlds.exe")
                print("Computer will shutdown in 30 seconds...")
                time.sleep(30)
                subprocess.run(["shutdown", "/s", "/t", "0"])
                raise SystemExit(f"Reached {lure_limit} lure limit. Computer shutdown initiated.")

            pyautogui.keyUp('a')
            pyautogui.keyUp('d')

            guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])

            strike_found      = False
            last_strike_time  = time.time()

            while True:
                if time.time() - last_take_time >= NO_TAKE_TIMEOUT:
                    print(f"\n[CRITICAL] No take for {NO_TAKE_TIMEOUT} seconds!")
                    restart_game()
                    world_miss_counter = 0
                    world_seen_counter = 0
                    last_take_time     = time.time()
                    last_strike_time   = time.time()
                    guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])

                loop_start    = time.time()
                click1_done   = False
                click2_done   = False
                click3_done   = False
                threshold1    = random.uniform(2.5, 3.8)
                threshold2    = random.uniform(5.0, 6.5)
                threshold3    = random.uniform(9.0, 11.0)

                while time.time() - loop_start < 25:
                    elapsed = time.time() - loop_start

                    if elapsed >= threshold1 and not click1_done:
                        guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])
                        click1_done = True

                    if elapsed >= threshold2 and not click2_done:
                        guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])
                        click2_done = True

                    if elapsed >= threshold3 and not click3_done:
                        guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])
                        click3_done = True

                    img_strike_raw = np.array(sct.grab(roi_strike))
                    img_strike     = cv2.cvtColor(img_strike_raw, cv2.COLOR_BGRA2BGR)

                    if find_image(img_strike, templates.get("strike"), threshold=0.65):
                        s_yem += 1
                        world_miss_counter = 0
                        time.sleep(random.uniform(0.2, 0.3))
                        pyautogui.keyDown('w')
                        time.sleep(random.uniform(0.04, 0.10))
                        pyautogui.keyUp('w')
                        strike_found = True
                        world_seen_counter = 0
                        break
                    time.sleep(random.uniform(0.04, 0.07))

                if strike_found:
                    break

                if time.time() - last_strike_time >= NO_STRIKE_TIMEOUT:
                    recovery_start = time.time()
                    print("\n[RECOVERY] No strike for timeout period, scanning for world screen...")
                    guvenli_tikla(*EMPTY_AREA_CLICK)
                    time.sleep(1.0)
                    guvenli_tikla(*EMPTY_AREA_CLICK)
                    time.sleep(0.5)

                    scan_start         = time.time()
                    disconnect_found   = False

                    while time.time() - scan_start < 10.0:
                        img_w_raw = np.array(sct.grab(roi_world))
                        img_w     = cv2.cvtColor(img_w_raw, cv2.COLOR_BGRA2BGR)

                        if find_image(img_w, templates.get("world"), threshold=0.60):
                            disconnect_found = True
                            break
                        time.sleep(0.5)

                    if disconnect_found:
                        world_seen_counter += 1
                        if world_seen_counter < 2:
                            world_miss_counter = 0
                            print("[RECOVERY] World screen detected, starting recovery...")
                            recovery_mode(sct)
                        else:
                            print("[RECOVERY] World screen seen twice without a strike.")
                            world_seen_counter = 0
                            world_miss_counter = 3
                    else:
                        world_miss_counter += 1
                        print(f"[RECOVERY] World screen not found. ({world_miss_counter}/3)")

                    if world_miss_counter >= 3:
                        restart_game()

                        world_miss_counter = 0
                        world_seen_counter = 0
                        last_take_time     = time.time()
                        recovery_start     = time.time()

                    last_take_time  += time.time() - recovery_start
                    last_strike_time = time.time()
                    guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])
                else:
                    guvenli_tikla(yem_atma_noktasi[0], yem_atma_noktasi[1])

            if not strike_found:
                continue

            minigame_started = False
            wait_for_take    = False
            fish_escaped     = False
            lure_stolen      = False

            wait_start = time.time()
            while time.time() - wait_start < 12:
                if "stolen" in templates:
                    img_stolen_raw = np.array(sct.grab(roi_strike))
                    img_stolen     = cv2.cvtColor(img_stolen_raw, cv2.COLOR_BGRA2BGR)
                    if find_image(img_stolen, templates["stolen"], threshold=0.65):
                        print(f"\r[Lures: {s_yem}] Caught: {s_tutulan} | Lure Stolen   ", end='', flush=True)
                        lure_stolen = True
                        break

                img_kutu_raw = np.array(sct.grab(roi_kutu))
                hsv_kutu     = cv2.cvtColor(cv2.cvtColor(img_kutu_raw, cv2.COLOR_BGRA2BGR), cv2.COLOR_BGR2HSV)

                w = get_initial_box_dimensions(hsv_kutu, box_lower, box_upper)
                if w > 30:
                    minigame_result  = play_minigame(sct, w)
                    minigame_started = True

                    if minigame_result == "landed":
                        wait_for_take = True
                    elif minigame_result == "lost":
                        fish_escaped  = True
                    break
                time.sleep(0.05)

            if lure_stolen:
                time.sleep(1)
                continue

            if fish_escaped:
                print(f"\r[Lures: {s_yem}] Caught: {s_tutulan}   ", end='', flush=True)
                time.sleep(2.5)
                continue

            take_found       = False
            take_start       = time.time()
            take_first_seen  = None

            while time.time() - take_start < 8:
                if fish_escaped:
                    break

                img_take_raw = np.array(sct.grab(roi_take))
                img_take     = cv2.cvtColor(img_take_raw, cv2.COLOR_BGRA2BGR)

                if find_image(img_take, templates.get("take"), threshold=0.60):
                    if take_first_seen is None:
                        take_first_seen = time.time()
                    elif time.time() - take_first_seen >= 0.7:
                        s_tutulan += 1
                        last_take_time     = time.time()
                        world_seen_counter = 0
                        print(f"\r[Lures: {s_yem}] Caught: {s_tutulan}   ", end='', flush=True)
                        time.sleep(random.uniform(0.1, 0.3))
                        pyautogui.keyDown('esc')
                        time.sleep(random.uniform(0.04, 0.10))
                        pyautogui.keyUp('esc')
                        time.sleep(1)
                        take_found = True
                        break
                else:
                    take_first_seen = None

                time.sleep(0.05)

            time.sleep(random.uniform(1.5, 2.4))


s_yem     = 0
s_tutulan = 0
_program_start = 0

if __name__ == "__main__":
    _program_start = time.time()
    try:
        main()
    except KeyboardInterrupt:
        pyautogui.keyUp('a')
        pyautogui.keyUp('d')
        save_stats(time.time() - _program_start, s_yem, s_tutulan)
        print("\nSystem stopped.")
    except SystemExit as e:
        pyautogui.keyUp('a')
        pyautogui.keyUp('d')
        save_stats(time.time() - _program_start, s_yem, s_tutulan)
        print(f"\n{e}")
    except Exception as e:
        pyautogui.keyUp('a')
        pyautogui.keyUp('d')
        save_stats(time.time() - _program_start, s_yem, s_tutulan)
        print(f"\n[ERROR] {type(e).__name__}: {e}")
        traceback.print_exc()
        input("\nPress ENTER to close...")