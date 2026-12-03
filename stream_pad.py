import os
import json
import socket
import time
import uuid
import pyautogui
import pyperclip
import comtypes
import pythoncom
import threading
import queue
import ctypes
from pynput import keyboard

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False

from flask import Flask, render_template_string, request, jsonify, send_from_directory
from zeroconf import ServiceInfo, Zeroconf

app = Flask(__name__)

CONFIG_FILE = 'config.json'
STATIC_DIR = 'icon'

if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR)

ALLOWED_TYPES = {
    'key', 'vol', 'bright', 'macro', 'text', 'open', 'trackpad', 'media',
    'cpu', 'ram', 'power', 'watt', 'timer', 'stopwatch'
}

recorded_keys = []
is_recording = False
mouse_queue = queue.Queue()

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000 

# ----------------------------
# ネットワーク・IP取得
# ----------------------------
def get_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try: 
        s.connect(('8.8.8.8', 1))
        ip_addr = s.getsockname()[0]
    except: 
        ip_addr = '127.0.0.1'
    finally: 
        s.close()
    return ip_addr

LOCAL_IP = get_ip()


# ----------------------------
# バックグラウンド ワーカー群
# ----------------------------
sys_info = {"cpu": 0, "ram": 0, "power": 100, "watt": 0.0}

def sys_worker():
    if not HAS_PSUTIL: return
    pythoncom.CoInitialize()
    try:
        import wmi
        c = wmi.WMI()
    except:
        c = None

    while True:
        try:
            sys_info["cpu"] = int(psutil.cpu_percent(interval=1.0))
            sys_info["ram"] = int(psutil.virtual_memory().percent)
            bat = psutil.sensors_battery()
            sys_info["power"] = int(bat.percent) if bat else 100

            watt_val = 0.0
            is_discharging = False

            if c:
                try:
                    for b in c.Win32_Battery():
                        if b.BatteryStatus == 1 and b.DischargeRate:
                            watt_val = b.DischargeRate / 1000.0
                            is_discharging = True
                            break
                except: pass
            
            if not is_discharging:
                watt_val = 15.0 + (sys_info["cpu"] / 100.0) * 65.0
            
            sys_info["watt"] = round(watt_val, 1)
        except: pass

if HAS_PSUTIL:
    threading.Thread(target=sys_worker, daemon=True).start()


def move_mouse_native(dx, dy):
    ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, int(dx), int(dy), 0, 0)

def mouse_worker():
    pyautogui.PAUSE = 0
    vx, vy = 0.0, 0.0
    sub_x, sub_y = 0.0, 0.0

    while True:
        try:
            timeout = 0.01 if abs(vx) > 0.1 or abs(vy) > 0.1 else None
            evt = mouse_queue.get(timeout=timeout)
            while True:
                action = evt.get('action')

                if action == 'move':
                    vx += float(evt.get('dx', 0))
                    vy += float(evt.get('dy', 0))
                elif action == 'click':
                    pyautogui.click(button=evt.get('button', 'left'))
                elif action == 'doubleclick':
                    pyautogui.doubleClick()
                elif action == 'down':
                    pyautogui.mouseDown(button=evt.get('button', 'left'))
                elif action == 'up':
                    pyautogui.mouseUp(button=evt.get('button', 'left'))
                elif action == 'scroll':
                    is_zoom = evt.get('is_zoom', False)
                    dy_scroll = int(evt.get('dy', 0))
                    dx_scroll = int(evt.get('dx', 0))
                    
                    if is_zoom:
                        pyautogui.keyDown('ctrl')
                        ctypes.windll.user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, dy_scroll, 0)
                        pyautogui.keyUp('ctrl')
                    else:
                        if dy_scroll != 0: ctypes.windll.user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, dy_scroll, 0)
                        if dx_scroll != 0: ctypes.windll.user32.mouse_event(MOUSEEVENTF_HWHEEL, 0, 0, dx_scroll, 0)
                evt = mouse_queue.get_nowait()
        except queue.Empty: pass

        if abs(vx) > 0.1 or abs(vy) > 0.1:
            step_x, step_y = vx * 0.35, vy * 0.35
            sub_x += step_x; sub_y += step_y
            move_x, move_y = int(sub_x), int(sub_y)
            sub_x -= move_x; sub_y -= move_y

            if move_x != 0 or move_y != 0: move_mouse_native(move_x, move_y)
            vx -= step_x; vy -= step_y
        else:
            vx, vy, sub_x, sub_y = 0.0, 0.0, 0.0, 0.0

        time.sleep(0.01)

threading.Thread(target=mouse_worker, daemon=True).start()


# ----------------------------
# Utility & Config
# ----------------------------
def is_local_request():
    return request.remote_addr in ('127.0.0.1', '::1', 'localhost', LOCAL_IP)

def clamp(value, low, high):
    return max(low, min(high, value))

def ensure_button_defaults(btn):
    return {
        'id': btn.get('id') or f"btn_{uuid.uuid4().hex[:8]}",
        'label': str(btn.get('label', '')),
        'type': btn.get('type', 'key') if btn.get('type', 'key') in ALLOWED_TYPES else 'key',
        'val': str(btn.get('val', '')),
        'icon': str(btn.get('icon', '')),
        'x': int(btn.get('x', 0) or 0),
        'y': int(btn.get('y', 0) or 0),
        'w': clamp(int(btn.get('w', 2) or 2), 1, 12),
        'h': clamp(int(btn.get('h', 2) or 2), 1, 12),
    }

def find_button_by_id(buttons, btn_id):
    for btn in buttons:
        if btn.get('id') == btn_id: return btn
    return None

def load_settings():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return [ensure_button_defaults(i) for i in data if isinstance(i, dict)]
        except: pass
    return []

def save_settings(data):
    validated = [ensure_button_defaults(i) for i in data if isinstance(i, dict)]
    with open(CONFIG_FILE + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(validated, f, indent=4, ensure_ascii=False)
    os.replace(CONFIG_FILE + '.tmp', CONFIG_FILE)


# ----------------------------
# Audio & Brightness
# ----------------------------
def get_volume_interface():
    comtypes.CoInitialize()
    try:
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume
    except:
        comtypes.CoUninitialize(); raise

def set_windows_volume(level):
    level = clamp(int(level), 0, 100)
    try:
        vol = get_volume_interface()
        if level == 0:
            vol.SetMute(1, None)
            vol.SetMasterVolumeLevelScalar(0.0, None)
        else:
            vol.SetMute(0, None)
            vol.SetMasterVolumeLevelScalar(level / 100.0, None)
        return True
    except: return False

def get_windows_volume():
    try:
        vol = get_volume_interface()
        if vol.GetMute(): return 0
        return clamp(int(vol.GetMasterVolumeLevelScalar() * 100), 0, 100)
    except: return 50

def set_windows_brightness(level):
    level = clamp(int(level), 0, 100)
    pythoncom.CoInitialize()
    try:
        import wmi
        c = wmi.WMI(namespace='wmi')
        methods = c.WmiMonitorBrightnessMethods()
        if methods: methods[0].WmiSetBrightness(level, 0)
    except: pass
    finally: pythoncom.CoUninitialize()

def get_windows_brightness():
    pythoncom.CoInitialize()
    try:
        import wmi
        c = wmi.WMI(namespace='wmi')
        b = c.WmiMonitorBrightness()
        if b: return clamp(int(b[0].CurrentBrightness), 0, 100)
        return 50
    except: return 50
    finally: pythoncom.CoUninitialize()


# ----------------------------
# Actions
# ----------------------------
def execute_button_action(btn):
    t, v = btn.get('type'), btn.get('val', '').strip()
    if t == 'key':
        keys = [k.strip() for k in v.split('+') if k.strip()]
        if keys: pyautogui.hotkey(*keys)
    elif t == 'text':
        pyperclip.copy(v); pyautogui.hotkey('ctrl', 'v')
    elif t == 'open':
        if v: os.startfile(v.strip('"'))
    elif t == 'macro':
        for cmd in [c.strip() for c in v.split(',') if c.strip()]:
            if cmd.startswith('key:'): pyautogui.press(cmd.replace('key:', '', 1).strip())
            elif cmd.startswith('hotkey:'): pyautogui.hotkey(*[k.strip() for k in cmd.replace('hotkey:', '', 1).split('+') if k.strip()])
            elif cmd.startswith('wait:'): time.sleep(float(cmd.replace('wait:', '', 1).strip()))
            elif cmd.startswith('text:'): pyperclip.copy(cmd.replace('text:', '', 1).strip()); pyautogui.hotkey('ctrl', 'v')
            elif cmd.startswith('open:'): 
                target = cmd.replace('open:', '', 1).strip().strip('"')
                if target: os.startfile(target)

def start_key_recorder():
    global recorded_keys, is_recording
    recorded_keys, is_recording = [], True
    def on_press(key):
        if not is_recording: return False
        try:
            k = key.name if hasattr(key, 'name') else key.char
            if k not in recorded_keys: recorded_keys.append(k)
        except: pass
    with keyboard.Listener(on_press=on_press) as listener:
        time.sleep(4)
        is_recording = False
        listener.stop()


# ----------------------------
# Routes
# ----------------------------
@app.route('/')
def index():
    icons = [f for f in os.listdir(STATIC_DIR) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.ico', '.svg'))]
    return render_template_string(HTML_TEMPLATE, buttons=load_settings(), is_local=is_local_request(), icons=icons)

@app.route('/api/save', methods=['POST'])
def api_save():
    save_settings(request.get_json(force=True)); return jsonify({"status": "ok"})

@app.route('/api/volume', methods=['POST'])
def api_volume():
    set_windows_volume(int(request.get_json(force=True).get('level', 50))); return jsonify({"status": "ok"})

@app.route('/api/get_volume')
def api_get_volume(): return jsonify({"level": get_windows_volume()})

@app.route('/api/brightness', methods=['POST'])
def api_brightness():
    set_windows_brightness(int(request.get_json(force=True).get('level', 50))); return jsonify({"status": "ok"})

@app.route('/api/get_brightness')
def api_get_brightness(): return jsonify({"level": get_windows_brightness()})

@app.route('/api/system')
def api_system(): return jsonify(sys_info)

@app.route('/api/mouse', methods=['POST'])
def api_mouse():
    mouse_queue.put(request.get_json(force=True)); return jsonify({"status": "ok"})

@app.route('/api/media', methods=['POST'])
def api_media():
    a = request.get_json(force=True).get('action')
    if a == 'playpause': pyautogui.press('playpause')
    elif a == 'next': pyautogui.press('nexttrack')
    elif a == 'prev': pyautogui.press('prevtrack')
    return jsonify({"status": "ok"})

@app.route('/action/<string:btn_id>', methods=['POST'])
def action(btn_id):
    btn = find_button_by_id(load_settings(), btn_id)
    if btn: execute_button_action(btn)
    return jsonify({"status": "ok"})

@app.route('/icon/<path:filename>')
def get_icon(filename): return send_from_directory(STATIC_DIR, filename)

@app.route('/api/record_start')
def api_record_start():
    threading.Thread(target=start_key_recorder).start(); return jsonify({"status": "started"})

@app.route('/api/record_get')
def api_record_get():
    return jsonify({"keys": "+".join([k.lower().replace('cmd', 'win') for k in recorded_keys]), "active": is_recording})


HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="ja">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <title>StreamPad Liquid</title>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/gridstack.js/9.2.2/gridstack.min.css" />
    <script src="https://cdnjs.cloudflare.com/ajax/libs/gridstack.js/9.2.2/gridstack-all.js"></script>
    <style>
        /* レイアウト崩れ・ペラペラを防ぐ必須設定 */
        * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }

        :root { 
            --bg-color: #000; 
            --accent: #fff; 
            --liquid-glow: rgba(255, 255, 255, 0.2);
            --glass-shine: rgba(255, 255, 255, 0.3);
        }

        html, body { 
            background-color: var(--bg-color);
            background-image: radial-gradient(circle at 50% 0%, #1f1f24 0%, #000 100%);
            color: white; 
            font-family: -apple-system, BlinkMacSystemFont, sans-serif; 
            margin: 0; height: 100vh; overflow: hidden; 
            user-select: none; -webkit-user-select: none; touch-action: none; 
        }

        body { display: flex; flex-direction: column; }
        .header { display: flex; justify-content: space-between; align-items: center; padding: 10px 20px; height: 50px; flex-shrink: 0; z-index: 10; position:relative;}
        .title { font-weight: 800; font-size: 1.2em; color: rgba(255,255,255,0.8); cursor: pointer; letter-spacing: -0.5px;}
        .top-actions { display: flex; gap: 10px; }
        .menu-btn { background: rgba(255,255,255,0.1); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); border: 1px solid rgba(255,255,255,0.1); color: white; padding: 10px 15px; border-radius: 12px; font-weight: bold; cursor: pointer; }
        
        /* 光の波紋がエリア外で切れないように visible に */
        .grid-wrap { flex: 1; min-height: 0; overflow: visible; touch-action: none; }
        .grid-stack { height: 100%; width: 100%; }

        /* --- Premium Liquid Glass Base --- */
        .grid-stack-item-content {
            background: rgba(255, 255, 255, 0.03) !important;
            border-radius: 28px !important;
            backdrop-filter: blur(25px);
            -webkit-backdrop-filter: blur(25px);
            border: 1px solid rgba(255, 255, 255, 0.05) !important;
            
            box-shadow: 
                0 20px 40px rgba(0, 0, 0, 0.6),
                inset 0 0 0 1px rgba(255, 255, 255, 0.05) !important;
            
            /* ペラペラ回避: 高さと幅を確実に確保 */
            display: block !important;
            position: absolute !important;
            inset: 0 !important;
            min-height: 100% !important;
            width: 100% !important;
            padding: 0 !important;
            overflow: hidden !important;
            cursor: pointer;
            
            transition: 
                transform 0.5s cubic-bezier(0.2, 0.8, 0.2, 1),
                box-shadow 0.5s cubic-bezier(0.2, 0.8, 0.2, 1),
                background 0.3s ease !important;
        }

        /* 表面の極細リムライト */
        .grid-stack-item-content::after {
            content: '';
            position: absolute;
            inset: 0;
            border-radius: 28px;
            padding: 1px;
            background: linear-gradient(135deg, var(--glass-shine), transparent 50%, rgba(0,0,0,0.5));
            mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
            -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
            mask-composite: exclude;
            -webkit-mask-composite: destination-out;
            pointer-events: none;
            z-index: 10;
        }

        /* 内部の波紋光 (正円固定サイズ) */
        .inner-liquid {
            position: absolute;
            top: 50%;
            left: 50%;
            width: 300px;
            height: 300px;
            border-radius: 50%;
            background: radial-gradient(circle, var(--liquid-glow) 0%, transparent 60%);
            transform: translate(-50%, -50%) scale(0);
            opacity: 0;
            transition: transform 0.6s cubic-bezier(0.2, 0.8, 0.2, 1), opacity 0.4s ease;
            z-index: 0;
            pointer-events: none;
        }

        .grid-stack-item-content.pressed {
            transform: scale(0.92) !important;
            box-shadow: 
                0 5px 15px rgba(0, 0, 0, 0.8),
                0 0 30px var(--liquid-glow) !important;
            background: rgba(255, 255, 255, 0.08) !important;
            z-index: 100;
        }

        .grid-stack-item-content.pressed .inner-liquid {
            transform: translate(-50%, -50%) scale(1);
            opacity: 1;
        }
        
        .grid-stack-item-content .btn-container > svg,
        .grid-stack-item-content .btn-container > img.btn-icon,
        .trackpad-container > svg, 
        .sys-container .circular-chart,
        .sys-container .hourglass,
        .vol-container > .vol-overlay > svg {
            filter: drop-shadow(0 0 10px rgba(255,255,255,0.1));
            transition: transform 0.5s cubic-bezier(0.2, 0.8, 0.2, 1), filter 0.3s ease;
        }
        
        .grid-stack-item-content.pressed .btn-container > svg,
        .grid-stack-item-content.pressed .btn-container > img.btn-icon,
        .grid-stack-item-content.pressed .trackpad-container > svg,
        .grid-stack-item-content.pressed .sys-container .circular-chart,
        .grid-stack-item-content.pressed .sys-container .hourglass,
        .grid-stack-item-content.pressed .vol-container > .vol-overlay > svg {
            transform: scale(1.1) translateY(-2px);
            filter: drop-shadow(0 0 20px rgba(255,255,255,0.5));
        }

        .grid-stack-item-content .btn-label { transition: color 0.3s ease, transform 0.5s cubic-bezier(0.2, 0.8, 0.2, 1); }
        .grid-stack-item-content.pressed .btn-label { color: #fff; }

        /* コンテナ類を絶対配置にしつつ中央揃え */
        .btn-container, .vol-container, .media-container, .trackpad-container, .sys-container {
            position: absolute;
            inset: 0;
            width: 100%;
            height: 100%;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            background: transparent !important;
            pointer-events: none;
            z-index: 2;
        }

        .btn-icon { width: 42%; height: 42%; max-width: 60px; max-height: 60px; object-fit: contain; pointer-events: none; margin-bottom: 5px; }
        .btn-label { font-size: 13px; font-weight: 600; color: rgba(255,255,255,0.75); pointer-events: none; text-align: center; width: 90%; line-height: 1.2; }

        .vol-fill { position: absolute; bottom: 0; left: 0; background: rgba(255,255,255,0.25); pointer-events: none; transition: width 0.05s linear, height 0.05s linear; }
        .vol-overlay { position: absolute; z-index: 5; mix-blend-mode: normal; display: flex; align-items: center; justify-content: center; pointer-events: none; flex-direction: column; gap: 6px; width: 100%; height: 100%; }
        .vol-overlay svg { width: 32px; height: 32px; fill: none; stroke: #fff; stroke-width: 2; opacity: 0.85; margin:0; }
        .vol-text { font-size: 14px; font-weight: 700; color: #fff; }

        .media-container { flex-direction: row; justify-content: space-evenly; pointer-events: auto; }
        .media-btn { display: flex; align-items: center; justify-content: center; height: 100%; flex: 1; opacity: 0.8; transition: 0.1s; cursor:pointer;}
        .media-btn:active { transform: scale(0.85); opacity: 1; }
        .media-btn svg { width: 35px; height: 35px; fill: #fff; filter: drop-shadow(0 2px 4px rgba(0,0,0,0.5)); margin:0; }
        @container (max-width: 120px) { .media-btn.side { display: none; } .media-btn.center svg { width: 48px; height: 48px; } }

        .trackpad-container { pointer-events: auto; }
        .trackpad-container svg { width: 36px; height: 36px; fill: #fff; margin-bottom: 6px; opacity:0.8;}
        .trackpad-container span { font-size: 11px; font-weight: 700; color: rgba(255,255,255,0.6); text-transform: uppercase; letter-spacing: 2px; }

        .sys-wrapper { position: relative; width: 50px; height: 50px; display: flex; align-items: center; justify-content: center; margin-bottom: 12px; }
        .circular-chart { position: absolute; inset: 0; width: 100%; height: 100%; }
        .circle-bg { fill: none; stroke: rgba(255,255,255,0.1); stroke-width: 3.5; }
        .circle { fill: none; stroke: rgba(255,255,255,0.9); stroke-width: 3.5; stroke-linecap: round; transition: stroke-dasharray 0.5s ease; }
        .sys-text { position:relative; font-weight:800; font-size:14px; color:#fff; z-index:2; margin-top:2px;}
        .sys-label { position:absolute; bottom:12%; font-size:10px; color:rgba(255,255,255,0.6); font-weight:700; letter-spacing:1px; }

        .time-text { font-size:24px; font-weight:800; font-variant-numeric: tabular-nums; color:#fff; margin-bottom:12px; }

        .edit-mode .grid-stack-item-content { border: 2px dashed rgba(255,255,255,0.5) !important; box-shadow: 0 0 20px rgba(255,255,255,0.2) !important; }
        #editor-backdrop { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.45); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); z-index: 1999; }
        #editor { display: none; position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%); background: rgba(28,28,30,0.85); backdrop-filter: blur(30px); -webkit-backdrop-filter: blur(30px); padding: 25px; border-radius: 30px; z-index: 2000; width: 85%; max-width: 360px; box-shadow: 0 20px 60px rgba(0,0,0,0.8); border: 1px solid rgba(255,255,255,0.1); }
        #editor h3 { margin-top: 0; font-weight: 700; letter-spacing: -0.5px; }
        input, select { width: 100%; margin: 8px 0 15px 0; padding: 12px; background: rgba(0,0,0,0.4); border: 1px solid rgba(255,255,255,0.1); color: white; border-radius: 12px; font-size: 16px; outline: none; box-sizing: border-box; }
        input:focus, select:focus { border-color: #fff; }
        .editor-actions { display: flex; gap: 10px; margin-top: 10px; }
        #macro-guide { display:none; background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.1); padding: 12px; border-radius: 12px; margin-bottom: 15px; font-size: 13px; color: #ccc; line-height: 1.5; }
    </style>
</head>
<body oncontextmenu="return false;">
    <div class="header">
        <div class="title" onclick="location.reload()">StreamPad</div>
        <div class="top-actions">
            {% if is_local %}
            <button class="menu-btn" style="display:none;" id="add-btn" onclick="addButton()">＋追加</button>
            <button class="menu-btn" onclick="toggleEdit()" id="edit-toggle">編集モード</button>
            {% endif %}
        </div>
    </div>

    <div class="grid-wrap"><div class="grid-stack"></div></div>
    
    <div id="editor-backdrop" onclick="closeEditor()"></div>
    <div id="editor">
        <h3>設定</h3>
        <label>表示名</label><input type="text" id="edit-label">
        <label>動作タイプ</label>
        <select id="edit-type" onchange="syncEditorVisibility()">
            <option value="key">ショートカット</option>
            <option value="macro">マクロ</option>
            <option value="text">定型文</option>
            <option value="open">パス起動</option>
            <option value="vol">音量ウィジェット</option>
            <option value="bright">明るさウィジェット</option>
            <option value="trackpad">トラックパッド</option>
            <option value="media">メディア操作</option>
            <option value="cpu">CPU使用率</option>
            <option value="ram">RAM使用率</option>
            <option value="power">バッテリー残量</option>
            <option value="watt">消費電力 (W)</option>
            <option value="timer">砂時計タイマー</option>
            <option value="stopwatch">ストップウォッチ</option>
        </select>

        <div id="edit-val-wrap">
            <label id="lbl-val">内容</label>
            <div id="macro-guide">
                <div style="font-weight:bold; color:#fff; margin-bottom:6px;">💡 マクロの書き方</div>
                • <code>key:enter</code> (キー)<br>
                • <code>hotkey:ctrl+c</code> (同時押し)<br>
                • <code>wait:0.5</code> (待機・秒)<br>
                • <code>text:文字</code> (文字入力)<br>
                • <code>open:C:\\...</code> (ファイル)<br>
            </div>
            <div id="key-rec-box" style="display:none;">
                <button class="menu-btn" style="background:rgba(255,255,255,0.2); width:100%; margin-bottom:15px" id="rec-start" onclick="startRecord()">キー記録開始</button>
            </div>
            <input type="text" id="edit-val" placeholder="入力してください">
        </div>

        <div id="edit-icon-wrap">
            <label>アイコン参照</label>
            <select id="edit-icon">
                <option value="">なし</option>
                {% for icon in icons %}<option value="{{ icon }}">{{ icon }}</option>{% endfor %}
            </select>
        </div>

        <div class="editor-actions">
            <button class="menu-btn" style="flex:2; background:rgba(255,255,255,0.3)" onclick="applyButtonChange()">保存</button>
            <button class="menu-btn" style="flex:1;" onclick="closeEditor()">閉じる</button>
        </div>
        <button class="menu-btn" style="background:rgba(255,59,48,0.8); width:100%; margin-top:10px" onclick="deleteButton()">削除</button>
    </div>

    <script>
        let isEdit = false;
        let currentButtonId = null;
        let buttons = {{ buttons|tojson }};
        let timers = {};

        const grid = GridStack.init({ column: 12, cellHeight: 80, margin: 12, disableOneColumnMode: true, float: true, staticGrid: true });

        const iconSpeaker = '<svg viewBox="0 0 24 24"><path d="M14,3.23V5.29C16.89,6.15 19,8.83 19,12C19,15.17 16.89,17.85 14,18.71V20.77C18,19.86 21,16.28 21,12C21,7.72 18,4.14 14,3.23M16.5,12C16.5,10.23 15.5,8.71 14,7.97V16.03C15.5,15.29 16.5,13.77 16.5,12M3,9V15H7L12,20V4L7,9H3Z"/></svg>';
        const iconMute = '<svg viewBox="0 0 24 24"><path d="M12,4L9.91,6.09L12,8.18M4.27,3L3,4.27L7.73,9H3V15H7L12,20V13.27L16.25,17.53C15.58,18.04 14.83,18.46 14,18.7V20.77C15.38,20.45 16.63,19.82 17.68,18.96L19.73,21L21,19.73L12,10.73M19,12C19,12.94 18.8,13.82 18.46,14.64L19.97,16.15C20.62,14.91 21,13.5 21,12C21,7.72 18,4.14 14,3.23V5.29C16.89,6.15 19,8.83 19,12M16.5,12C16.5,10.23 15.5,8.71 14,7.97V10.18L16.45,12.63C16.48,12.43 16.5,12.22 16.5,12Z"/></svg>';
        const iconBrightness = '<svg viewBox="0 0 24 24" fill="#fff" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5" /><line x1="12" y1="3" x2="12" y2="4" stroke-width="2.5"/><line x1="12" y1="20" x2="12" y2="21" stroke-width="2.5"/><line x1="3" y1="12" x2="4" y2="12" stroke-width="2.5"/><line x1="20" y1="12" x2="21" y2="12" stroke-width="2.5"/><line x1="5.64" y1="5.64" x2="6.35" y2="6.35" stroke-width="2.5"/><line x1="17.65" y1="17.65" x2="18.36" y2="18.36" stroke-width="2.5"/><line x1="5.64" y1="18.36" x2="6.35" y2="17.65" stroke-width="2.5"/><line x1="17.65" y1="6.35" x2="18.36" y2="5.64" stroke-width="2.5"/></svg>';
        const iconPlayPause = '<svg viewBox="0 0 24 24"><path d="M8,5.14V19.14L19,12.14L8,5.14Z"/></svg>';
        const iconPrev = '<svg viewBox="0 0 24 24"><path d="M6,18V6H8V18H6M9.5,12L18,6V18L9.5,12Z"/></svg>';
        const iconNext = '<svg viewBox="0 0 24 24"><path d="M16,18V6H18V18H16M6,18L14.5,12L6,6V18Z"/></svg>';
        const iconTrackpad = '<svg viewBox="0 0 24 24"><path d="M4,4H20A2,2 0 0,1 22,6V18A2,2 0 0,1 20,20H4A2,2 0 0,1 2,18V6A2,2 0 0,1 4,4M4,6V18H20V6H4M12,16A2,2 0 0,0 14,14A2,2 0 0,0 12,12A2,2 0 0,0 10,14A2,2 0 0,0 12,16Z"/></svg>';

        function createCircleChart(id, label, unit='%') {
            return `
                <div class="sys-container">
                    <div class="sys-wrapper">
                        <svg viewBox="0 0 36 36" class="circular-chart">
                            <path class="circle-bg" d="M18 2.0845 a 15.9155 15.9155 0 0 1 0 31.831 a 15.9155 15.9155 0 0 1 0 -31.831" />
                            <path class="circle" id="sys-arc-${id}" stroke-dasharray="0, 100" d="M18 2.0845 a 15.9155 15.9155 0 0 1 0 31.831 a 15.9155 15.9155 0 0 1 0 -31.831" />
                        </svg>
                        <div class="sys-text"><span id="sys-val-${id}">0</span><span style="font-size:9px; margin-left:1px;">${unit}</span></div>
                    </div>
                    <div class="sys-label">${label}</div>
                </div>`;
        }

        function renderButtons() {
            grid.removeAll();
            buttons.forEach((b) => {
                let html = '<div class="inner-liquid"></div>';
                
                if (b.type === 'vol' || b.type === 'bright') {
                    const isV = b.h >= b.w;
                    html += `
                        <div class="vol-container" id="widget-box-${b.id}">
                            <div class="vol-fill" id="widget-fill-${b.id}" style="${isV ? 'width:100%; height:0%' : 'height:100%; width:0%'}"></div>
                            <div class="vol-overlay"><div id="widget-icon-${b.id}">${b.type === 'vol' ? iconSpeaker : iconBrightness}</div><div class="vol-text" id="widget-text-${b.id}">0%</div></div>
                        </div>`;
                } else if (b.type === 'media') {
                    html += `<div class="media-container" id="widget-box-${b.id}"><div class="media-btn side" data-action="prev">${iconPrev}</div><div class="media-btn center" data-action="playpause">${iconPlayPause}</div><div class="media-btn side" data-action="next">${iconNext}</div></div>`;
                } else if (b.type === 'trackpad') {
                    html += `<div class="trackpad-container" id="widget-box-${b.id}">${iconTrackpad}<span>Trackpad</span></div>`;
                } else if (b.type === 'cpu') {
                    html += createCircleChart(b.id, 'CPU');
                } else if (b.type === 'ram') {
                    html += createCircleChart(b.id, 'RAM');
                } else if (b.type === 'power') {
                    html += createCircleChart(b.id, 'BATTERY');
                } else if (b.type === 'watt') {
                    html += createCircleChart(b.id, 'WATTS', 'W');
                } else if (b.type === 'stopwatch') {
                    html += `<div class="sys-container"><div class="time-text" id="time-txt-${b.id}">00:00.0</div><div class="sys-label">${escapeHtml(b.label||'STOPWATCH')}</div></div>`;
                    if(!timers[b.id]) timers[b.id] = { running:false, elapsed:0, last:0, type:'sw' };
                } else if (b.type === 'timer') {
                    let min = parseFloat(b.val) || 3;
                    html += `
                    <div class="sys-container">
                        <div style="margin-bottom:8px; margin-top:-4px;" class="hourglass">
                            <svg viewBox="0 0 40 60" width="22" height="33">
                                <path d="M 5,5 L 35,5 L 35,15 L 23,30 L 35,45 L 35,55 L 5,55 L 5,45 L 17,30 L 5,15 Z" fill="none" stroke="#fff" stroke-width="3" stroke-linejoin="round"/>
                                <g clip-path="url(#clip-top-${b.id})"><path d="M 8,8 L 32,8 L 32,14 L 20,29 L 8,14 Z" fill="#fff"/></g>
                                <g clip-path="url(#clip-bot-${b.id})"><path d="M 20,31 L 32,46 L 32,52 L 8,52 L 8,46 Z" fill="#fff"/></g>
                                <defs>
                                    <clipPath id="clip-top-${b.id}"><rect id="rect-top-${b.id}" x="0" y="8" width="40" height="21" /></clipPath>
                                    <clipPath id="clip-bot-${b.id}"><rect id="rect-bot-${b.id}" x="0" y="52" width="40" height="0" /></clipPath>
                                </defs>
                            </svg>
                        </div>
                        <div class="time-text" style="font-size:20px; margin-bottom:12px;" id="time-txt-${b.id}">00:00</div>
                        <div class="sys-label">${escapeHtml(b.label||'TIMER')}</div>
                    </div>`;
                    if(!timers[b.id]) timers[b.id] = { running:false, elapsed:0, last:0, total: min*60*1000, type:'tm' };
                    else { timers[b.id].total = min*60*1000; timers[b.id].elapsed = 0; timers[b.id].running = false; }
                } else {
                    const icon = b.icon ? `<img src="/icon/${encodeURIComponent(b.icon)}" class="btn-icon">` : '';
                    html += `<div class="btn-container">${icon}<span class="btn-label">${escapeHtml(b.label || '')}</span></div>`;
                }

                const widgetOptions = { w: b.w, h: b.h, id: b.id, content: html };
                if (b.x !== undefined && b.x !== null) widgetOptions.x = b.x;
                if (b.y !== undefined && b.y !== null) widgetOptions.y = b.y;
                
                // x,yが存在しない（新規追加時）に自動配置をONにするガード処理
                if (!('x' in widgetOptions) || !('y' in widgetOptions)) {
                    widgetOptions.autoPosition = true;
                }

                const widget = grid.addWidget(widgetOptions);
                if (widget) {
                    const content = widget.querySelector('.grid-stack-item-content');
                    if (b.type === 'trackpad') bindTrackpad(content);
                    else { bindPressEffect(content); bindPointerBehavior(content, b); }
                }
            });
            updateAllWidgets();
            updateSysWidgets();
        }

        function formatTime(ms, isSw) {
            let totalSec = Math.floor(ms / 1000);
            let m = String(Math.floor(totalSec / 60)).padStart(2, '0');
            let s = String(totalSec % 60).padStart(2, '0');
            if (isSw) {
                let ms1 = String(Math.floor((ms % 1000) / 100));
                return `${m}:${s}.${ms1}`;
            }
            return `${m}:${s}`;
        }
        
        function loopTimers() {
            let now = Date.now();
            for (let id in timers) {
                let t = timers[id];
                if (t.running) {
                    t.elapsed += (now - t.last);
                    t.last = now;
                }
                
                let elText = document.getElementById(`time-txt-${id}`);
                if (!elText) continue;

                if (t.type === 'sw') {
                    elText.innerText = formatTime(t.elapsed, true);
                } else if (t.type === 'tm') {
                    let remain = t.total - t.elapsed;
                    if (remain <= 0) { 
                        remain = t.total;
                        t.elapsed = 0;
                        t.running = false; 
                    }
                    elText.innerText = formatTime(remain, false);
                    
                    let p = remain / t.total;
                    if(p < 0) p = 0;
                    
                    let rectTop = document.getElementById(`rect-top-${id}`);
                    let rectBot = document.getElementById(`rect-bot-${id}`);
                    if(rectTop && rectBot) {
                        rectTop.setAttribute('y', 8 + 21 * (1 - p));
                        rectTop.setAttribute('height', 21 * p);
                        rectBot.setAttribute('y', 52 - 21 * (1 - p));
                        rectBot.setAttribute('height', 21 * (1 - p));
                    }
                }
            }
            requestAnimationFrame(loopTimers);
        }
        requestAnimationFrame(loopTimers);

        let pendingMoveX = 0, pendingMoveY = 0;
        let isMouseSending = false;
        
        setInterval(() => {
            if ((pendingMoveX !== 0 || pendingMoveY !== 0) && !isMouseSending) {
                let dx = pendingMoveX, dy = pendingMoveY;
                pendingMoveX = 0; pendingMoveY = 0;
                isMouseSending = true;
                
                fetch('/api/mouse', { method: 'POST', keepalive: true, body: JSON.stringify({action: 'move', dx: dx, dy: dy}) })
                .catch(()=>{}).finally(() => { isMouseSending = false; });
            }
        }, 8); 

        function getPinchDist(e) { return Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY); }

        function bindTrackpad(content) {
            let lastTapTime = 0, initialX = 0, initialY = 0, lastX = 0, lastY = 0, hasMoved = false;
            let tpState = 'IDLE', maxTouches = 0, initialPinchDist = 0;
            let lx0=0, ly0=0, lx1=0, ly1=0;

            content.style.touchAction = 'none';

            content.addEventListener('touchstart', e => {
                if(isEdit) return;
                e.preventDefault(); content.classList.add('pressed');
                
                let touches = e.touches;
                maxTouches = Math.max(maxTouches, touches.length);
                
                if (touches.length === 1) {
                    lastX = initialX = touches[0].clientX; lastY = initialY = touches[0].clientY;
                    hasMoved = false;
                    tpState = (Date.now() - lastTapTime < 300) ? 'DRAG_READY' : 'TOUCH1';
                } else if (touches.length === 2) {
                    tpState = 'TOUCH2';
                    lx0 = touches[0].clientX; ly0 = touches[0].clientY;
                    lx1 = touches[1].clientX; ly1 = touches[1].clientY;
                    initialPinchDist = getPinchDist(e);
                    hasMoved = false;
                }
            }, {passive: false});

            content.addEventListener('touchmove', e => {
                if(isEdit) return;
                e.preventDefault();
                let touches = e.touches;
                maxTouches = Math.max(maxTouches, touches.length);
                
                if (touches.length === 1) {
                    let cx = touches[0].clientX, cy = touches[0].clientY;
                    if (Math.hypot(cx - initialX, cy - initialY) > 3) hasMoved = true;
                    
                    if (tpState === 'DRAG_READY' && hasMoved) {
                        tpState = 'DRAGGING';
                        fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'down', button: 'left'})});
                    }
                    
                    if (tpState === 'TOUCH1' || tpState === 'DRAGGING') {
                        let sensitivity = window.devicePixelRatio > 1 ? 1.5 : 2.0;
                        pendingMoveX += (cx - lastX) * sensitivity;
                        pendingMoveY += (cy - lastY) * sensitivity;
                        lastX = cx; lastY = cy;
                    }
                } else if (touches.length === 2) {
                    let cx0 = touches[0].clientX, cy0 = touches[0].clientY;
                    let cx1 = touches[1].clientX, cy1 = touches[1].clientY;
                    
                    let dx0 = cx0 - lx0, dy0 = cy0 - ly0;
                    let dx1 = cx1 - lx1, dy1 = cy1 - ly1;
                    
                    let dot = dx0*dx1 + dy0*dy1;
                    let pDist = getPinchDist(e);
                    let distDelta = Math.abs(pDist - initialPinchDist);
                    let moveDist = Math.max(Math.hypot(dx0, dy0), Math.hypot(dx1, dy1));
                    
                    if (tpState === 'TOUCH2') {
                        if (moveDist > 2 || distDelta > 5) {
                            if (dot > 0 && distDelta < 15) tpState = 'SCROLLING';
                            else if (dot < 0 || distDelta >= 15) tpState = 'PINCHING';
                        }
                    }

                    if (tpState === 'SCROLLING') {
                        hasMoved = true;
                        let avgDx = (dx0 + dx1) / 2;
                        let avgDy = (dy0 + dy1) / 2;
                        fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'scroll', dx: -avgDx * 2.0, dy: avgDy * 2.0})});
                    } else if (tpState === 'PINCHING') {
                        if (Math.abs(pDist - initialPinchDist) > 10) {
                            hasMoved = true;
                            let z = (pDist - initialPinchDist) > 0 ? 100 : -100;
                            initialPinchDist = pDist;
                            fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'scroll', dy: z, is_zoom: true})});
                        }
                    }
                    lx0 = cx0; ly0 = cy0; lx1 = cx1; ly1 = cy1;
                }
            }, {passive: false});

            content.addEventListener('touchend', e => {
                if(isEdit) return;
                e.preventDefault();
                if (e.touches.length === 0) {
                    content.classList.remove('pressed');
                    let now = Date.now();
                    
                    if (tpState === 'DRAGGING') {
                        fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'up', button: 'left'})});
                        lastTapTime = 0;
                    } else if (!hasMoved) {
                        if (maxTouches === 1) {
                            if (tpState === 'DRAG_READY') {
                                fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'doubleclick'})});
                                lastTapTime = 0;
                            } else {
                                fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'click', button: 'left'})});
                                lastTapTime = now;
                            }
                        } else if (maxTouches === 2) {
                            fetch('/api/mouse', {method:'POST', keepalive: true, body: JSON.stringify({action: 'click', button: 'right'})});
                            lastTapTime = 0;
                        }
                    } else { lastTapTime = 0; }
                    
                    tpState = 'IDLE'; maxTouches = 0; hasMoved = false;
                }
            }, {passive: false});
        }

        function bindPressEffect(el) {
            const clear = () => el.classList.remove('pressed');
            el.addEventListener('pointerdown', () => el.classList.add('pressed'));
            el.addEventListener('pointerup', clear);
            el.addEventListener('pointerleave', clear);
            el.addEventListener('pointercancel', clear);
        }

        function bindPointerBehavior(content, button) {
            if (!content) return;
            
            let pressTimer = null;
            let isLongPress = false;
            let startX = 0, startY = 0;
            let isDragging = false;

            // タッチとマウスの両方に対応した確実なドラッグ・クリック判定
            content.addEventListener('pointerdown', (e) => {
                startX = e.clientX;
                startY = e.clientY;
                isDragging = false;

                if (!isEdit) {
                    isLongPress = false;
                    pressTimer = setTimeout(() => { isLongPress = true; }, 500);

                    if (button.type === 'vol' || button.type === 'bright') {
                        startWidgetSlide(e, button.id, button.type, button.h >= button.w);
                    }
                }
            });

            content.addEventListener('pointermove', (e) => {
                if (Math.hypot(e.clientX - startX, e.clientY - startY) > 10) {
                    isDragging = true;
                }
            });

            content.addEventListener('pointerup', (e) => {
                if (pressTimer) clearTimeout(pressTimer);
                
                // 動かした場合はGridStackのドラッグなのでクリックとみなさない
                if (isDragging) return;

                if (isEdit) {
                    openEditor(button.id);
                    return;
                }

                // 通常モード時のアクション実行
                if (button.type === 'media') {
                    let btn = e.target.closest('.media-btn');
                    if(btn) fetch('/api/media', { method:'POST', body: JSON.stringify({action: btn.getAttribute('data-action')}) });
                } else if (button.type === 'stopwatch') {
                    let t = timers[button.id];
                    if (isLongPress) { t.elapsed = 0; t.running = false; } 
                    else { 
                        t.running = !t.running; 
                        if(t.running) t.last = Date.now();
                    }
                } else if (button.type === 'timer') {
                    let t = timers[button.id];
                    t.elapsed = 0;
                    t.running = true;
                    t.last = Date.now();
                } else if (!['vol', 'bright', 'trackpad', 'cpu', 'ram', 'power', 'watt'].includes(button.type)) {
                    triggerAction(button.id);
                }
            });
        }

        function triggerAction(btnId) { fetch('/action/' + encodeURIComponent(btnId), { method: 'POST' }).catch(err => console.error(err)); }

        let sliderTimer = null;
        function sendSlider(type, level, force) {
            const endpoint = (type === 'vol') ? '/api/volume' : '/api/brightness';
            if (force) {
                if (sliderTimer) clearTimeout(sliderTimer);
                fetch(endpoint, { method: 'POST', body: JSON.stringify({ level: level }) });
                return;
            }
            if (sliderTimer) return;
            sliderTimer = setTimeout(() => { fetch(endpoint, { method: 'POST', body: JSON.stringify({ level: level }) }); sliderTimer = null; }, 80);
        }

        function startWidgetSlide(e, btnId, type, isVertical) {
            const el = document.getElementById(`widget-box-${btnId}`);
            if (!el) return;
            let lastValue = null;

            const update = (moveEvent) => {
                const rect = el.getBoundingClientRect();
                let v = isVertical ? (100 - ((moveEvent.clientY - rect.top) / rect.height * 100)) : ((moveEvent.clientX - rect.left) / rect.width * 100);
                v = Math.max(0, Math.min(100, Math.round(v)));
                
                const fill = document.getElementById(`widget-fill-${btnId}`);
                const icon = document.getElementById(`widget-icon-${btnId}`);
                const text = document.getElementById(`widget-text-${btnId}`);
                if (fill) fill.style[isVertical ? 'height' : 'width'] = v + '%';
                if (icon && type === 'vol') icon.innerHTML = (v === 0) ? iconMute : iconSpeaker;
                if (text) text.textContent = v + '%';

                sendSlider(type, v, false);
                lastValue = v;
            };

            const stop = () => {
                window.removeEventListener('pointermove', update); window.removeEventListener('pointerup', stop);
                if (lastValue !== null) sendSlider(type, lastValue, true);
            };
            window.addEventListener('pointermove', update); window.addEventListener('pointerup', stop);
            update(e);
        }

        function updateAllWidgets() {
            fetch('/api/get_volume').then(r => r.json()).then(data => {
                buttons.forEach(b => {
                    if (b.type === 'vol') {
                        const fill = document.getElementById(`widget-fill-${b.id}`);
                        const icon = document.getElementById(`widget-icon-${b.id}`);
                        const text = document.getElementById(`widget-text-${b.id}`);
                        if(fill) fill.style[b.h >= b.w ? 'height' : 'width'] = data.level + '%';
                        if(icon) icon.innerHTML = (data.level === 0) ? iconMute : iconSpeaker;
                        if(text) text.textContent = data.level + '%';
                    }
                });
            });
            fetch('/api/get_brightness').then(r => r.json()).then(data => {
                buttons.forEach(b => {
                    if (b.type === 'bright') {
                        const fill = document.getElementById(`widget-fill-${b.id}`);
                        const text = document.getElementById(`widget-text-${b.id}`);
                        if(fill) fill.style[b.h >= b.w ? 'height' : 'width'] = data.level + '%';
                        if(text) text.textContent = data.level + '%';
                    }
                });
            });
        }

        function updateSysWidgets() {
            fetch('/api/system').then(r => r.json()).then(data => {
                buttons.forEach(b => {
                    if (['cpu', 'ram', 'power', 'watt'].includes(b.type)) {
                        const arc = document.getElementById(`sys-arc-${b.id}`);
                        const txt = document.getElementById(`sys-val-${b.id}`);
                        let val = data[b.type] || 0;
                        
                        if (b.type === 'watt') {
                            if(arc) arc.setAttribute('stroke-dasharray', `${Math.min(val, 100)}, 100`);
                            if(txt) txt.textContent = Number(val).toFixed(1);
                        } else {
                            if(arc) arc.setAttribute('stroke-dasharray', `${val}, 100`);
                            if(txt) txt.textContent = val;
                        }
                    }
                });
            });
        }

        // ---------- エディタ処理 ----------
        function toggleEdit() {
            isEdit = !isEdit;
            document.body.classList.toggle('edit-mode');
            document.getElementById('edit-toggle').innerText = isEdit ? '完了' : '編集モード';
            document.getElementById('add-btn').style.display = isEdit ? 'block' : 'none';
            grid.setStatic(!isEdit);
            if (!isEdit) syncLayoutAndSave();
        }

        function openEditor(btnId) {
            currentButtonId = btnId;
            const b = getButtonById(btnId);
            if (!b) return;
            document.getElementById('edit-label').value = b.label || '';
            document.getElementById('edit-type').value = b.type || 'key';
            document.getElementById('edit-val').value = b.val || '';
            document.getElementById('edit-icon').value = b.icon || '';
            syncEditorVisibility();
            document.getElementById('editor-backdrop').style.display = 'block';
            document.getElementById('editor').style.display = 'block';
        }

        function closeEditor() {
            document.getElementById('editor-backdrop').style.display = 'none';
            document.getElementById('editor').style.display = 'none';
            currentButtonId = null;
        }

        function syncEditorVisibility() {
            const type = document.getElementById('edit-type').value;
            const noValTypes = ['vol', 'bright', 'trackpad', 'media', 'cpu', 'ram', 'power', 'watt', 'stopwatch'];
            
            document.getElementById('edit-val-wrap').style.display = noValTypes.includes(type) ? 'none' : 'block';
            document.getElementById('edit-icon-wrap').style.display = noValTypes.includes(type) ? 'none' : 'block';
            
            document.getElementById('key-rec-box').style.display = (type === 'key') ? 'block' : 'none';
            document.getElementById('macro-guide').style.display = (type === 'macro') ? 'block' : 'none';
            
            if (type === 'timer') {
                document.getElementById('edit-icon-wrap').style.display = 'none';
                document.getElementById('lbl-val').innerText = 'タイマー時間 (分)';
                document.getElementById('edit-val').placeholder = '例: 3 (3分タイマーになります)';
            } else {
                document.getElementById('lbl-val').innerText = '内容';
                document.getElementById('edit-val').placeholder = 'キー、文章、パスなど';
            }
        }

        function startRecord() {
            const btn = document.getElementById('rec-start');
            btn.innerText = "記録中... (4秒間)";
            fetch('/api/record_start');
            let timer = setInterval(() => {
                fetch('/api/record_get').then(r => r.json()).then(data => {
                    document.getElementById('edit-val').value = data.keys;
                    if(!data.active) { clearInterval(timer); btn.innerText = "キー記録開始"; }
                });
            }, 500);
        }

        function addButton() {
            // Nullによるクラッシュを防ぐため、WとHだけを持たせてオートポジショニングさせる
            buttons.push({ id: generateButtonId(), label: '', type: 'key', val: 'win', icon: '', w: 2, h: 2 });
            renderButtons(); 
            grid.setStatic(!isEdit);
            syncLayoutAndSave();
        }

        function applyButtonChange() {
            const b = getButtonById(currentButtonId);
            if (!b) return;
            b.label = document.getElementById('edit-label').value;
            b.type = document.getElementById('edit-type').value;
            b.val = document.getElementById('edit-val').value;
            b.icon = document.getElementById('edit-icon').value;
            
            const noValTypes = ['vol', 'bright', 'trackpad', 'media', 'cpu', 'ram', 'power', 'watt', 'stopwatch'];
            if (noValTypes.includes(b.type)) { b.icon = ''; b.val = ''; }
            if (b.type === 'timer') b.icon = '';
            
            closeEditor(); 
            renderButtons(); 
            grid.setStatic(!isEdit);
            syncLayoutAndSave();
        }

        function deleteButton() {
            if (!currentButtonId) return;
            buttons = buttons.filter(b => b.id !== currentButtonId);
            closeEditor(); 
            renderButtons(); 
            grid.setStatic(!isEdit);
            syncLayoutAndSave();
        }

        function syncLayoutAndSave() {
            grid.getGridItems().forEach(el => {
                const n = el.gridstackNode; const b = getButtonById(n.id);
                if (b) { b.x = n.x; b.y = n.y; b.w = n.w; b.h = n.h; }
            });
            fetch('/api/save', { method: 'POST', body: JSON.stringify(buttons) });
        }

        function escapeHtml(text) { return String(text).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#039;'); }

        renderButtons();
        setInterval(updateAllWidgets, 2000);
        setInterval(updateSysWidgets, 2000);
    </script>
</body>
</html>
"""


if __name__ == '__main__':
    info = ServiceInfo("_http._tcp.local.", "streampad._http._tcp.local.", addresses=[socket.inet_aton(LOCAL_IP)], port=5000, server="streampad.local.")
    zc = Zeroconf(); zc.register_service(info)

    print("\n" + "═"*60)
    print("  🚀 Premium Liquid Glass 適用完了！")
    print("  スマホやタブレットから接続:")
    print(f"  🔗 http://streampad.local:5000")
    print(f"  🔗 http://{LOCAL_IP}:5000")
    print("═"*60 + "\n")

    try: app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=False)
    finally: zc.unregister_service(info); zc.close()
