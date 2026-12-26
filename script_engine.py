"""Script parsing, playback and browser recording for ClickPilot.

Recorder and clipboard handling adapted from funny4875/DocPilot script_engine.py.
"""
import ctypes
import json
import math
import re
import secrets
import time
from urllib.parse import urlsplit
import win32clipboard
from selenium.webdriver.chrome.webdriver import WebDriver as ChromeDriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import (StaleElementReferenceException,
    ElementClickInterceptedException, ElementNotInteractableException)

RECORDER = r'''(() => {
 if (window.__docRecorder) return;
 window.__docRecorder = true; window.__docRecording = true;
 function path(el) {
   if (el.id && document.querySelectorAll('[id="' + CSS.escape(el.id) + '"]').length === 1)
     return '//*[@id=' + JSON.stringify(el.id) + ']';
   let parts = [];
   while (el && el.nodeType === 1) {
     let n = 1, s = el.previousElementSibling;
     while (s) { if (s.tagName === el.tagName) n++; s = s.previousElementSibling; }
     parts.unshift(el.tagName.toLowerCase() + '[' + n + ']'); el = el.parentElement;
   }
   return '/' + parts.join('/');
 }
 function record(obj) { console.error('__DOC_ACTION__' + JSON.stringify(obj)); }
 document.addEventListener('click', e => {
   if (window.__docRecording && e.isTrusted && e.target instanceof Element && !e.target.closest('select')) record({action:'click', xpath:path(e.target)});
 }, true);
 let saved = new WeakMap();
 if (document.activeElement instanceof HTMLInputElement || document.activeElement instanceof HTMLTextAreaElement) saved.set(document.activeElement, document.activeElement.value);
 document.addEventListener('focusin', e => {
   if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) saved.set(e.target, e.target.value);
 }, true);
 function saveInput(el) {
   if (!window.__docKeyboard || !(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return;
   if (['checkbox','radio','file','button','submit'].includes(el.type)) return;
   if (saved.get(el) === el.value) return;
   saved.set(el, el.value);
   record({action:'clear', xpath:path(el)});
   record({action:'send_keys', xpath:path(el), value:el.type === 'password' ? '${PIN}' : el.value});
 }
 window.__docFlush = () => { if (window.__docRecording) saveInput(document.activeElement); };
 document.addEventListener('paste', e => {
   if (!window.__docRecording || !window.__docKeyboard || !e.isTrusted || !(e.target instanceof Element)) return;
   const el = e.target;
   if (!e.clipboardData || !e.clipboardData.types.includes('text/plain')) {
     record({action:'paste', xpath:path(el), value:'', error:'剪貼簿沒有可錄製的純文字'});
     return;
   }
   if ((el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) && el.value && saved.get(el) !== el.value)
     saveInput(el);
   record({action:'paste', xpath:path(el), value:el.type === 'password' ? '${PIN}' : e.clipboardData.getData('text/plain')});
   el.addEventListener('input', () => { saved.set(el, el.value); }, {once:true});
 }, true);
 document.addEventListener('change', e => {
   if (!window.__docRecording || !e.isTrusted) return;
   if (e.target instanceof HTMLSelectElement) {
     const el = e.target;
     record({action:'select', xpath:path(el), options:Array.from(el.options).map((o, i) => ({o, i})).filter(x => x.o.selected).map(x => ({index:x.i, value:x.o.value, text:x.o.text}))});
   } else saveInput(e.target);
 }, true);
 document.addEventListener('keydown', e => {
   if (!window.__docRecording || !window.__docKeyboard || !e.isTrusted || !(e.target instanceof Element)) return;
   if (e.target.closest('select')) return;
   const editing = e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement;
   const names = {Enter:'ENTER', Tab:'TAB', Escape:'ESCAPE', ArrowUp:'ARROW_UP', ArrowDown:'ARROW_DOWN', ArrowLeft:'ARROW_LEFT', ArrowRight:'ARROW_RIGHT', Home:'HOME', End:'END', PageUp:'PAGE_UP', PageDown:'PAGE_DOWN', Insert:'INSERT', Delete:'DELETE', Backspace:'BACKSPACE', ' ':'SPACE'};
   const shortcut = e.ctrlKey || e.altKey || e.metaKey;
   if (shortcut && e.key.toLowerCase() === 'v' && e.ctrlKey && !e.altKey && !e.metaKey) return;
   if (['Control','Shift','Alt','Meta'].includes(e.key)) return;
   if (editing && !shortcut && !['Enter','Tab','Escape'].includes(e.key)) return;
   const value = names[e.key] || (/^F([1-9]|1[0-2])$/.test(e.key) ? e.key : (shortcut || !editing) && e.key.length === 1 ? e.key : null);
   if (!value) return;
   saveInput(e.target);
   const modifiers = [];
   if (e.ctrlKey) modifiers.push('CONTROL');
   if (e.altKey) modifiers.push('ALT');
   if (e.shiftKey) modifiers.push('SHIFT');
   if (e.metaKey) modifiers.push('META');
   record({action:'key', xpath:path(e.target), value, modifiers});
 }, true);
})();'''


def paste_text(element, value):
    """Save clipboard data before temporarily replacing it with paste text."""
    user32 = ctypes.windll.user32
    kernel = ctypes.windll.kernel32
    kernel.GlobalSize.argtypes = [ctypes.c_void_p]
    kernel.GlobalSize.restype = ctypes.c_size_t
    kernel.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel.GlobalAlloc.restype = ctypes.c_void_p
    kernel.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    backup = []
    win32clipboard.OpenClipboard()
    try:
        fmt = 0
        while True:
            fmt = win32clipboard.EnumClipboardFormats(fmt)
            if not fmt:
                break
            # GDI and metafile handles are not global memory and cannot be copied safely here.
            if fmt in (2, 3, 9, 14):
                raise RuntimeError('剪貼簿包含圖片或其他無法安全還原的格式；請先複製純文字再執行。')
            handle = user32.GetClipboardData(fmt)
            size = kernel.GlobalSize(handle) if handle else 0
            ptr = kernel.GlobalLock(handle) if size else None
            if not ptr:
                raise RuntimeError(f'無法備份剪貼簿格式 {fmt}，已停止貼上。')
            try:
                backup.append((fmt, ctypes.string_at(ptr, size)))
            finally:
                kernel.GlobalUnlock(handle)
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(value, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    try:
        element.click()
        element.send_keys(Keys.CONTROL, 'v')
    finally:
        win32clipboard.OpenClipboard()
        try:
            unchanged = (win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT) and
                         win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) == value)
            if unchanged:
                win32clipboard.EmptyClipboard()
                for fmt, data in backup:
                    handle = kernel.GlobalAlloc(2, len(data))
                    if not handle:
                        raise RuntimeError('還原剪貼簿時記憶體不足。')
                    ptr = kernel.GlobalLock(handle)
                    if not ptr:
                        kernel.GlobalFree(handle)
                        raise RuntimeError('無法還原剪貼簿。')
                    ctypes.memmove(ptr, data, len(data))
                    kernel.GlobalUnlock(handle)
                    if not user32.SetClipboardData(fmt, handle):
                        kernel.GlobalFree(handle)
                        raise RuntimeError(f'無法還原剪貼簿格式 {fmt}。')
        finally:
            win32clipboard.CloseClipboard()


def create_browser():
    marker = 'ClickPilotCapture' + secrets.token_hex(16)
    options = Options()
    options.set_capability('goog:loggingPrefs', {'browser': 'ALL'})
    options.add_argument('--auto-select-tab-capture-source-by-title=' + marker)
    driver = ChromeDriver(options=options)
    driver._clickpilot_capture_marker = marker
    driver._clickpilot_first_tab = driver.current_window_handle
    return driver


def valid_url(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme.lower() in ('http', 'https') and bool(parsed.hostname) and not any(c.isspace() for c in url) and parsed.port != 0
    except (TypeError, ValueError):
        return False


VARIABLE = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}')
READ_ACTIONS = ('read_text', 'read_value', 'read_attribute', 'ocr')
OUTPUT_ACTIONS = READ_ACTIONS + ('set',)


def resolve_text(value, variables):
    def replace(match):
        name = match.group(1)
        if name not in variables:
            raise ValueError(f'變數 {name} 尚未定義')
        return variables[name]
    return VARIABLE.sub(replace, value)


def required_inputs(steps):
    """Legacy external inputs remain prompts; outputs must be assigned before use."""
    outputs = {s['into'] for _, s in steps if s['action'] in OUTPUT_ACTIONS}
    assigned, inputs = set(), set()
    for line, step in steps:
        for field in ('value', 'xpath', 'url', 'attribute'):
            for name in VARIABLE.findall(step[field] if isinstance(step.get(field), str) else ''):
                if name in outputs and name not in assigned:
                    raise ValueError(f'第 {line} 行：變數 {name} 必須先取得或設定，再使用')
                if name not in outputs:
                    inputs.add(name)
        if step['action'] in OUTPUT_ACTIONS:
            assigned.add(step['into'])
    return sorted(inputs)


class ImageRecognizer:
    def __init__(self):
        self.engine = None

    def recognize(self, png, case='keep'):
        if self.engine is None:
            try:
                import ddddocr
            except ImportError as exc:
                raise RuntimeError('缺少圖片辨識套件，請安裝 requirements.txt 中的 ddddocr。') from exc
            self.engine = ddddocr.DdddOcr(show_ad=False)
        text = self.engine.classification(png).strip()
        if not text:
            raise ValueError('圖片未辨識出文字，已停止，未填入欄位。')
        return text.upper() if case == 'upper' else text.lower() if case == 'lower' else text


KEY_NAMES = {'ENTER', 'TAB', 'ESCAPE', 'ARROW_UP', 'ARROW_DOWN', 'ARROW_LEFT', 'ARROW_RIGHT', 'HOME', 'END', 'PAGE_UP', 'PAGE_DOWN', 'INSERT', 'DELETE', 'BACKSPACE', 'SPACE'} | {f'F{i}' for i in range(1, 13)}


def parse_script(content):
    steps = []
    for number, line in enumerate(content.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#') or re.fullmatch(r'<====.*====>', line.strip()):
            continue
        try:
            step = json.loads(line)
            if not isinstance(step, dict) or step.get('action') not in ('click', 'clear', 'send_keys', 'paste', 'key', 'select', 'wait', 'wait_for', 'navigate', 'close_browser', 'video_start', 'video_pause', 'video_stop') + OUTPUT_ACTIONS:
                raise ValueError('需指定有效的 action')
            action = step['action']
            if action not in ('set', 'wait', 'navigate', 'close_browser', 'video_start', 'video_pause', 'video_stop') and (not isinstance(step.get('xpath'), str) or not step['xpath'].strip()):
                raise ValueError('需指定有效的 xpath')
            if action in OUTPUT_ACTIONS and (not isinstance(step.get('into'), str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', step['into'])):
                raise ValueError('into 變數名稱須以英文字母或底線開頭，僅含英數及底線')
            if action == 'set' and not isinstance(step.get('value'), str):
                raise ValueError('set 需指定文字 value')
            if action == 'read_attribute' and (not isinstance(step.get('attribute'), str) or not step['attribute'].strip()):
                raise ValueError('需指定 attribute 屬性名稱')
            if action == 'ocr' and step.get('case', 'keep') not in ('keep', 'upper', 'lower'):
                raise ValueError('case 必須是 keep、upper 或 lower')
            if action == 'navigate' and (not isinstance(step.get('url'), str) or not (VARIABLE.search(step['url']) or valid_url(step['url']))):
                raise ValueError('url 必須是完整的 http:// 或 https:// 網址')
            if action == 'video_start' and any(k in step for k in ('x','y','w','h')):
                from video_recorder import validate_region
                validate_region(step)
            if action == 'video_start' and 'reuse_region' in step and not isinstance(step['reuse_region'], bool):
                raise ValueError('reuse_region 必須是 true 或 false')
            if 'name' in step and not isinstance(step['name'], str):
                raise ValueError('name 必須是文字')
            if step.get('error'):
                raise ValueError(str(step['error']))
            if action in ('send_keys', 'paste', 'key') and not isinstance(step.get('value'), str):
                raise ValueError('需指定文字 value')
            if action == 'key':
                value = step['value']
                if not (len(value) == 1 or value.upper() in KEY_NAMES):
                    raise ValueError('不支援的按鍵')
                modifiers = step.get('modifiers', [])
                if not isinstance(modifiers, list) or any(m not in ('CONTROL', 'ALT', 'SHIFT', 'META') for m in modifiers) or len(set(modifiers)) != len(modifiers):
                    raise ValueError('modifiers 必須是有效且不重複的修飾鍵清單')
            if action == 'select':
                options = step.get('options')
                if not isinstance(options, list) or any(not isinstance(o, dict) or isinstance(o.get('index'), bool) or not isinstance(o.get('index'), int) or o['index'] < 0 or not isinstance(o.get('value'), str) or not isinstance(o.get('text'), str) for o in options) or len({o['index'] for o in options}) != len(options):
                    raise ValueError('select 需指定有效的 options 清單')
            for key in ('seconds', 'timeout'):
                if key in step:
                    val = step[key]
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0 or (key == 'timeout' and val == 0):
                        raise ValueError(f'{key} 必須是有效的非負秒數，timeout 須大於 0')
            if action == 'wait' and 'seconds' not in step:
                raise ValueError('wait 需指定 seconds')
            steps.append((number, step))
        except (ValueError, TypeError) as exc:
            raise ValueError(f'第 {number} 行格式錯誤：{exc}') from exc
    if not steps:
        raise ValueError('腳本沒有執行步驟。')
    return steps


class Stopped(Exception):
    pass


def run_script(driver, steps, count, variables, stop, progress, on_driver_changed=None, on_region_changed=None):
    from video_recorder import TabVideoRecorder
    recorder = TabVideoRecorder(driver, stop, on_region_changed)
    try:
        _run_script(driver, steps, count, variables, stop, progress, recorder, on_driver_changed)
        if recorder.state != 'idle':
            raise RuntimeError('腳本結束時分頁錄影尚未結束，請加入結束錄影指令。')
        return recorder.output
    finally:
        if recorder.state != 'idle':
            try:
                recorder.finish()
            except Exception:
                recorder.cleanup()


def _run_script(driver, steps, count, variables, stop, progress, recorder, on_driver_changed):
    initial_variables = dict(variables)
    recognizer = ImageRecognizer()
    for cycle in range(1, count + 1):
        variables = dict(initial_variables)
        for line, step in steps:
            if stop.is_set():
                raise Stopped()
            action = step['action']
            progress(cycle, line, step)
            try:
                step = dict(step)
                for field in ('value', 'xpath', 'url', 'attribute'):
                    if isinstance(step.get(field), str):
                        step[field] = resolve_text(step[field], variables)
                if action == 'set':
                    variables[step['into']] = step['value']
                    continue
                if driver is None and action not in ('wait', 'navigate', 'video_pause', 'video_stop') and not (action == 'video_start' and recorder.state == 'paused'):
                    raise RuntimeError('目前沒有開啟 Chrome，請先加入「開啟網址」指令。')
                if action == 'close_browser':
                    if recorder.state != 'idle' and recorder.driver is driver:
                        raise RuntimeError('目前 Chrome 正在錄影，請先加入「結束錄影」指令。')
                    driver.quit()
                    driver = None
                    if on_driver_changed:
                        on_driver_changed(None)
                    continue
                if action == 'video_start':
                    if recorder.state == 'idle': recorder.driver = driver
                    region = {k:step[k] for k in ('x','y','w','h')} if 'x' in step else None
                    recorder.start(reuse_region=step.get('reuse_region', False), region=region)
                    continue
                if action == 'video_pause':
                    recorder.pause()
                    continue
                if action == 'video_stop':
                    output = recorder.finish()
                    progress(cycle, line, {'name': f'影片已儲存：{output}'})
                    continue
                if action == 'navigate':
                    if not valid_url(step['url']):
                        raise ValueError('url 必須是完整的 http:// 或 https:// 網址')
                    new_driver = create_browser()
                    try:
                        new_driver.get(step['url'])
                        if on_driver_changed:
                            on_driver_changed(new_driver)
                    except Exception:
                        new_driver.quit()
                        raise
                    driver = new_driver
                    continue
                if action == 'wait':
                    if stop.wait(step['seconds']):
                        raise Stopped()
                    continue
                deadline = time.monotonic() + step.get('timeout', 15)
                stable_element = None
                stable_since = None
                value = step.get('value', '')
                while True:
                    if stop.is_set():
                        raise Stopped()
                    try:
                        elements = driver.find_elements(By.XPATH, step['xpath'])
                        element = next((e for e in elements if e.is_displayed() and (action in READ_ACTIONS or e.is_enabled())), None)
                        if element is not None and action == 'ocr' and element.tag_name.lower() == 'img':
                            if not driver.execute_script('return arguments[0].complete && arguments[0].naturalWidth > 0', element):
                                element = None
                        if element is not None:
                            if action == 'wait_for': break
                            current = (element.id, element.rect)
                            if current != stable_element:
                                stable_element, stable_since = current, time.monotonic()
                            if time.monotonic() - stable_since < min(.4, step.get('timeout', 15) * .25):
                                element = None
                        else:
                            stable_element, stable_since = None, None
                        if element is not None:
                            if action == 'click': element.click()
                            elif action == 'clear': element.clear()
                            elif action == 'send_keys': element.send_keys(value)
                            elif action == 'paste': paste_text(element, value)
                            elif action == 'key':
                                key = getattr(Keys, value.upper()) if value.upper() in KEY_NAMES else value
                                element.send_keys(*(getattr(Keys, m) for m in step.get('modifiers', [])), key, Keys.NULL)
                            elif action == 'select':
                                select = Select(element)
                                options = step['options']
                                if not select.is_multiple and len(options) != 1:
                                    raise ValueError('單選選單必須有一個選項')
                                available = select.options
                                for option in options:
                                    index = option['index']
                                    if index >= len(available) or available[index].get_attribute('value') != option['value'] or available[index].get_property('text') != option['text']:
                                        raise ValueError(f'選單第 {index + 1} 個選項與錄製時不同')
                                if select.is_multiple: select.deselect_all()
                                for option in options: select.select_by_index(option['index'])
                            elif action == 'read_text': variables[step['into']] = element.text
                            elif action == 'read_value': variables[step['into']] = str(element.get_property('value') or '')
                            elif action == 'read_attribute':
                                result = element.get_dom_attribute(step['attribute'])
                                if result is None:
                                    raise ValueError(f"元件沒有 {step['attribute']} 屬性")
                                variables[step['into']] = result
                            elif action == 'ocr':
                                result = recognizer.recognize(element.screenshot_as_png, step.get('case', 'keep'))
                                if stop.is_set():
                                    raise Stopped()
                                variables[step['into']] = result
                            break
                    except (StaleElementReferenceException, ElementClickInterceptedException, ElementNotInteractableException):
                        stable_element, stable_since = None, None
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"等待可見且可操作的元件超過 {step.get('timeout', 15)} 秒：{step['xpath']}")
                    if stop.wait(min(.2, remaining)):
                        raise Stopped()

            except Stopped:
                raise
            except Exception as exc:
                raise RuntimeError(f"第 {cycle} 次、第 {line} 行（{step.get('name') or action}）失敗：{exc}") from exc


def start_recording(driver, record_keyboard=True):
    source = 'window.__docKeyboard = ' + json.dumps(record_keyboard) + ';' + RECORDER
    identifier = driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {'source': source})['identifier']
    try:
        driver.execute_script(source + '; window.__docRecording = true;')
        driver.get_log('browser')
    except Exception:
        driver.execute_cdp_cmd('Page.removeScriptToEvaluateOnNewDocument', {'identifier': identifier})
        raise
    return identifier


def read_recording(driver):
    actions = []
    marker = '__DOC_ACTION__'
    for entry in driver.get_log('browser'):
        message = entry.get('message', '')
        if marker not in message:
            continue
        try:
            payload = json.loads(message[message.index('"' + marker):])
            action = json.loads(payload[len(marker):])
            names = {'click':'點擊', 'clear':'清空輸入欄位', 'send_keys':'輸入文字', 'paste':'貼上文字', 'key':'按下按鍵', 'select':'選取選單選項'}
            action = {'name': action.get('name') or names.get(action.get('action'), action.get('action', '操作')), **{k: v for k, v in action.items() if k != 'name'}}
            action.setdefault('timeout', 15)
            actions.append(action)
        except (ValueError, TypeError):
            continue
    return actions


def stop_recording(driver, identifier):
    driver.execute_cdp_cmd('Page.removeScriptToEvaluateOnNewDocument', {'identifier': identifier})
    driver.execute_script('if (window.__docFlush) window.__docFlush(); window.__docRecording = false;')
