"""PC 프로그램 창 녹화기 — 고른 창 하나만 녹화해 매뉴얼을 만든다 (자동 실행 매크로는 만들지 않음).

실행:
  python -m recorder.window_record --hwnd <창 번호> --name 이름 [--control 제어파일] [--keep-values]
  창 번호는 관리 화면이 /api/windows 로 보여 주는 목록에서 고른다.

녹화 방식 (회사 PC 보안을 고려):
  - 키보드·마우스를 가로채지(후킹) 않는다. 0.03초마다 마우스 단추 상태만 읽어 클릭을 찾고,
    키보드는 Enter·Esc(단계로 기록)와 Tab(다음 칸으로 옮겨 간 것 확인)만 본다. 누른 글자는 기록하지 않는다.
  - 클릭이 '고른 창' 또는 같은 프로그램의 대화상자·메뉴 위일 때만 기록한다. 다른 창·바탕화면 클릭은 무시.
  - 클릭한 순간 그 창만 캡처한다(PrintWindow — 위에 겹친 다른 프로그램 창은 찍히지 않음). 클릭 위치에 빨간 원 표시.
  - Windows 접근성 기능(UI Automation)으로 클릭한 대상의 이름·종류(버튼·메뉴·입력 칸…)를 읽는다.
  - 입력 칸은 클릭 전후 값을 비교해 '입력함'만 기록한다. 값은 --keep-values일 때만 저장, 비밀번호 칸은 항상 저장 안 함.
  - 제어 파일({"pause": bool, "stop": bool})로 일시정지·끝내기. 고른 창을 닫아도 끝난다.

저장:
  recordings/<이름_시각>/events.json   ("kind": "window")
  recordings/<...>/screenshots/001.jpg ...
"""
import argparse
import ctypes
import json
import os
import re
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Callable

from .excel_com import dpi_scale, grab_window, save_jpeg, set_dpi_aware
from .record import RECORDINGS_DIR, safe_name

user32 = ctypes.windll.user32
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND

POLL = 0.03                          # 마우스 상태를 읽는 간격(초)
DOUBLE_SEC, DOUBLE_PX = 0.5, 6       # 이 안에 같은 곳을 다시 누르면 더블클릭
DRAG_PX = 12                         # 누른 채 이만큼 움직이면 끌기
MOUSE = {"left": 0x01, "right": 0x02}
STEP_KEYS = {0x0D: "Enter", 0x1B: "Esc"}
VK_TAB = 0x09
GA_ROOT = 2
OWN_TITLE = "업무 녹화 매크로 AI"    # 이 프로그램의 관리 화면·실행 창은 목록에서 뺀다

TYPE_KO = {
    "ButtonControl": "버튼", "SplitButtonControl": "버튼", "MenuItemControl": "메뉴", "MenuBarControl": "메뉴 모음",
    "TabItemControl": "탭", "ListItemControl": "목록 항목", "TreeItemControl": "트리 항목", "DataItemControl": "표 항목",
    "CheckBoxControl": "체크박스", "RadioButtonControl": "선택 단추", "ComboBoxControl": "선택 상자",
    "EditControl": "입력 칸", "DocumentControl": "문서 영역", "HyperlinkControl": "링크", "TextControl": "글자",
    "HeaderItemControl": "머리글", "ImageControl": "그림", "PaneControl": "영역", "WindowControl": "창",
    "TableControl": "표", "DataGridControl": "표", "ListControl": "목록", "TreeControl": "트리",
    "GroupControl": "묶음", "CustomControl": "항목", "ToolBarControl": "도구 모음", "SpinnerControl": "숫자 칸",
    "SliderControl": "슬라이더", "CalendarControl": "달력", "TitleBarControl": "제목 표시줄",
    "ScrollBarControl": "스크롤 막대", "ThumbControl": "스크롤 막대", "StatusBarControl": "상태 표시줄",
}
GENERIC = {"PaneControl", "WindowControl", "GroupControl", "CustomControl", "TextControl", "ImageControl"}
EDITABLE = {"EditControl", "DocumentControl", "ComboBoxControl"}
SKIP = {"TitleBarControl", "ScrollBarControl", "ThumbControl"}   # 창 옮기기·스크롤은 업무 단계가 아님
CLICKY = {"ButtonControl", "SplitButtonControl", "MenuItemControl", "TabItemControl", "ListItemControl", "TreeItemControl",
          "HyperlinkControl", "CheckBoxControl", "RadioButtonControl", "DataItemControl"}
BROWSERS = {"msedge.exe", "chrome.exe", "whale.exe", "firefox.exe", "iexplore.exe", "opera.exe", "brave.exe"}


def _screen_scale(hwnd: int) -> float:
    """그 창이 있는 화면의 배율 (100% = 1.0, 150% = 1.5)."""
    try:
        mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)   # MONITOR_DEFAULTTONEAREST
        x, y = ctypes.c_uint(), ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(x), ctypes.byref(y))
        return x.value / 96 if x.value else 1.0
    except Exception:
        return 1.0


# ------------------------------------------------------------------ 창 정보

def pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def title_of(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, n + 1)
    return buf.value


def exe_of(pid: int) -> str:
    """프로세스 실행 파일 이름 (권한이 없어 못 읽으면 '')."""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        k32.CloseHandle(h)


def rect_of(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _cloaked(hwnd: int) -> bool:
    """보이는 것처럼 표시되지만 실제로는 숨은 창 (Windows 앱이 백그라운드에 있을 때 등)."""
    v = ctypes.c_int(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        return False
    return bool(v.value)


def list_windows() -> list[dict]:
    """녹화할 수 있는 창 목록: 작업 표시줄에 보이는 일반 창 (제목 있음, 이 프로그램 창 제외)."""
    set_dpi_aware()
    out: list[dict] = []
    own = {os.getpid()}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        try:
            if not user32.IsWindowVisible(h) or user32.GetWindow(h, 4) or _cloaked(h):   # 4 = GW_OWNER
                return True
            if user32.GetWindowLongW(h, -20) & 0x80:   # WS_EX_TOOLWINDOW
                return True
            title = title_of(h).strip()
            if not title or title == "Program Manager" or OWN_TITLE in title or "냥비서" in title:
                return True
            pid = pid_of(h)
            if pid in own:
                return True
            out.append({"hwnd": int(h), "title": title, "exe": exe_of(pid), "minimized": bool(user32.IsIconic(h))})
        except Exception:
            pass
        return True

    user32.EnumWindows(each, 0)
    return out


# ------------------------------------------------------------------ 클릭한 대상 (UI Automation)

def _auto():
    import uiautomation as auto   # 무거워서 녹화할 때만 불러옴
    return auto


def _info(c) -> dict:
    def get(attr, default=""):
        try:
            v = getattr(c, attr)
            return v if v is not None else default
        except Exception:
            return default
    t = get("ControlTypeName")
    return {"name": " ".join(str(get("Name")).split())[:80], "type": t,
            "type_ko": TYPE_KO.get(t) or get("LocalizedControlType") or "항목",
            "automation_id": str(get("AutomationId"))[:60], "class": str(get("ClassName"))[:60],
            "password": bool(get("IsPassword", False))}


def describe(ctrl) -> tuple[dict, object, list[str]]:
    """클릭한 대상 정보. 이름 없는 그림·글자를 눌렀으면 이름 있는 상위 대상(버튼 등)으로 올라간다.

    돌려주는 값: (대상 정보, 대상 컨트롤, 상위 이름들 — 바깥쪽부터)
    """
    chain = []
    c = ctrl
    for _ in range(5):
        if c is None:
            break
        info = _info(c)
        if info["type"] == "WindowControl" and chain:
            break
        chain.append((info, c))
        try:
            c = c.GetParentControl()
        except Exception:
            break
    if not chain:
        return {"name": "", "type": "", "type_ko": "항목", "automation_id": "", "class": "", "password": False}, ctrl, []
    pick = next((x for x in chain if x[0]["name"] and x[0]["type"] not in GENERIC), None) \
        or next((x for x in chain if x[0]["name"]), None) or chain[0]
    idx = chain.index(pick)
    path = [x[0]["name"] for x in chain[idx + 1:] if x[0]["name"] and x[0]["type"] not in ("WindowControl",)][:3]
    return pick[0], pick[1], list(reversed(path))


OMNIBOX_NAME = re.compile(r"주소.*검색|검색.*주소|address and search|address bar|주소창", re.I)


def find_omnibox(root: int):
    """브라우저 창의 주소창(입력 칸)을 접근성으로 찾는다 (엣지·크롬: 클래스 OmniboxViewViews). 못 찾으면 None."""
    try:
        auto = _auto()
        t0 = time.monotonic()
        for c, _ in auto.WalkControl(auto.ControlFromHandle(root), maxDepth=16):
            if time.monotonic() - t0 > 0.6:
                break
            try:
                if c.ControlTypeName == "EditControl" and ("Omnibox" in (c.ClassName or "") or OMNIBOX_NAME.search(c.Name or "")):
                    return c
            except Exception:
                continue
    except Exception:
        return None
    return None


def read_value(c) -> str | None:
    """입력 칸의 지금 값 (읽을 수 없으면 None)."""
    try:
        p = c.GetPattern(_auto().PatternId.ValuePattern)
        if p is not None:
            return str(p.Value)
    except Exception:
        pass
    try:
        return str(c.GetLegacyIAccessiblePattern().Value)
    except Exception:
        return None


# ------------------------------------------------------------------ 녹화기

def _pressed(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _cursor() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


ACTION_KO = {"click": "클릭", "double_click": "더블클릭", "right_click": "오른쪽 클릭", "drag": "끌기",
             "input": "입력", "key": "키", "start": "시작"}


class WindowRecorder:
    def __init__(self, hwnd: int, out_dir: Path, keep_values: bool = False, log: Callable[[str], None] = print,
                 mask: bool = True):
        set_dpi_aware()
        self.mask, self.masked = mask, 0   # 🔒 사진 속 개인정보 자동 가리기 · 가린 곳 수
        self.hwnd, self.pid = hwnd, pid_of(hwnd)
        self.app = exe_of(self.pid)
        self.title = title_of(hwnd)
        self.out_dir, self.keep_values, self.log = out_dir, keep_values, log
        self.events: list[dict] = []
        self.focus: dict | None = None      # 지금 입력 중인 칸 {ctrl, info, before, window_title, root}
        self.last_click: dict | None = None  # 더블클릭 판단용 {button, x, y, t, ev}
        self.pending: dict | None = None     # 누르고 있는 단추 {button, x, y, ev}
        self.paused = False

    # --- 도우미
    def belongs(self, root: int) -> bool:
        return bool(root) and (root == self.hwnd or pid_of(root) == self.pid)

    def shot(self, root: int, point: tuple[int, int] | None = None) -> str:
        """그 창만 캡처해 저장 (point가 있으면 빨간 원). 실패하면 ''."""
        # 창 녹화는 '다른 창은 찍지 않음' 약속이 있어, 화면 복사 예비 방법은 그 창이 맨 앞일 때만 쓴다
        fg = user32.GetForegroundWindow()
        front = bool(fg) and user32.GetAncestor(fg, GA_ROOT) == root
        img = grab_window(root, allow_screen=front) or (grab_window(self.hwnd, allow_screen=False) if root != self.hwnd else None)
        if img is None:
            return ""
        if self.mask:   # 🔒 개인정보 입력 칸·글자 위치를 접근성으로 찾아 검게 칠함 (빨간 원보다 먼저)
            try:
                from recorder import privacy
                l0, t0, _, _ = rect_of(root)
                boxes = privacy.window_boxes(root, l0, t0, dpi_scale(root))
                if boxes:
                    privacy.black_boxes(img, boxes)
                    self.masked += len(boxes)
            except Exception:
                pass
        if point:
            from PIL import ImageDraw
            left, top, _, _ = rect_of(root)
            s = dpi_scale(root) if img is not None else 1.0
            x, y = (point[0] - left) / s, (point[1] - top) / s
            d = ImageDraw.Draw(img)
            for r, w in ((20, 4), (3, 0)):   # 바깥 원 + 작은 점 (누른 곳의 글자가 가려지지 않게)
                if w:
                    d.ellipse((x - r, y - r, x + r, y + r), outline=(230, 30, 30), width=w)
                else:
                    d.ellipse((x - r, y - r, x + r, y + r), fill=(230, 30, 30))
        rel = f"screenshots/{len(self.events) + 1:03d}.jpg"
        try:
            save_jpeg(img, self.out_dir / rel)
        except Exception:
            return ""
        return rel

    def add(self, ev: dict) -> dict:
        ev = {"seq": len(self.events) + 1, "time": datetime.now().isoformat(timespec="seconds"), **ev}
        self.events.append(ev)
        el = ev.get("element") or {}
        what = f"{el.get('type_ko', '')} '{el.get('name') or '(이름 없음)'}'" if el else ev.get("key", "")
        if ev["type"] == "input":
            what += " · 비밀번호(값 저장 안 함)" if ev.get("password") else (f" · 값 '{ev['value']}'" if ev.get("value") else " · 값 저장 안 함")
        if ev["type"] == "start":
            what = f"'{ev['window_title']}' ({ev.get('app', '')})"
        self.log(f"  [{ev['seq']:03d}] {ACTION_KO.get(ev['type'], ev['type'])} · {what}")
        return ev

    # --- 이벤트
    def start(self, activate: bool = True) -> None:
        if activate:   # 고른 창을 앞으로 (최소화돼 있으면 원래 크기로)
            if user32.IsIconic(wintypes.HWND(self.hwnd)):
                user32.ShowWindow(wintypes.HWND(self.hwnd), 9)   # SW_RESTORE
                time.sleep(0.3)
            try:
                user32.SetForegroundWindow(wintypes.HWND(self.hwnd))
            except Exception:
                pass
        shot = self.shot(self.hwnd)
        self.add({"type": "start", "window_title": self.title, "app": self.app, "screenshot": shot})

    def flush_input(self) -> None:
        """입력 중이던 칸의 값이 바뀌었으면 '입력' 단계로 기록."""
        f, self.focus = self.focus, None
        if not f:
            return
        pw = f["info"]["password"]
        now = read_value(f["ctrl"])
        # 비밀번호 칸은 Windows가 값을 숨겨 바뀐 것을 알 수 없다 → 그 칸을 눌렀으면 입력한 것으로 본다
        if not pw and (now is None or now == f["before"] or (f["before"] is None and not now.strip())):
            return
        # 브라우저 주소창은 '입력한 값도 기록'을 꺼도 값을 남긴다 — 주소·검색어가 없으면 다시 실행할 수 없음
        omni = "Omnibox" in (f["info"].get("class") or "") or bool(OMNIBOX_NAME.search(f["info"].get("name") or ""))
        keep = (self.keep_values or (omni and self.app in BROWSERS)) and not pw
        shot = self.shot(f["root"]) if keep else f["shot"]   # 값을 저장하지 않으면 입력 뒤 화면도 새로 찍지 않음
        self.add({"type": "input", "element": f["info"], "window_title": f["window_title"], "dialog": f["root"] != self.hwnd,
                  "value": str(now)[:200] if keep and now is not None else "", "password": pw, "screenshot": shot})

    def watch_input(self, ctrl, info: dict, root: int, shot: str) -> None:
        if info["type"] in EDITABLE or info["password"]:
            self.focus = {"ctrl": ctrl, "info": info, "before": read_value(ctrl), "window_title": title_of(root),
                          "root": root, "shot": shot}

    def on_click(self, x: int, y: int, button: str, root: int, ctrl=None) -> dict | None:
        """마우스를 누른 순간. ctrl을 주면 그 대상을 쓴다 (시험용)."""
        now = time.time()
        lc = self.last_click
        if lc and lc["button"] == button and now - lc["t"] < DOUBLE_SEC \
                and abs(lc["x"] - x) <= DOUBLE_PX and abs(lc["y"] - y) <= DOUBLE_PX and lc["ev"]["type"] == "click":
            lc["ev"]["type"] = "double_click"
            self.log(f"  [{lc['ev']['seq']:03d}] → 더블클릭")
            self.last_click = None
            return lc["ev"]
        self.flush_input()
        if ctrl is None:
            try:
                ctrl = _auto().ControlFromPoint(x, y)
            except Exception:
                ctrl = None
        info, target, path = describe(ctrl) if ctrl is not None else (
            {"name": "", "type": "", "type_ko": "항목", "automation_id": "", "class": "", "password": False}, None, [])
        if info["type"] in SKIP:
            return None
        shot = self.shot(root, (x, y))
        left, top, _, _ = rect_of(root)
        ev = self.add({"type": "right_click" if button == "right" else "click", "x": x - left, "y": y - top,
                       "element": info, "path": path, "window_title": title_of(root), "dialog": root != self.hwnd,
                       "screenshot": shot})
        self.last_click = {"button": button, "x": x, "y": y, "t": now, "ev": ev}
        if target is not None and info["type"] == "CheckBoxControl":
            self.check_watch = (ev, target)   # 단추를 뗀 뒤 체크 상태를 읽는다 (누르는 순간에는 아직 안 바뀜)
        if target is not None:
            self.watch_input(target, info, root, shot)
        return ev

    def read_check(self) -> None:
        """방금 누른 체크박스의 상태(체크됨/해제)를 기록에 남긴다 — 실행 때 '바꾸기'가 아니라 '그 상태로 맞추기'."""
        w, self.check_watch = getattr(self, "check_watch", None), None
        if not w:
            return
        ev, c = w
        try:
            time.sleep(0.15)
            ev["checked"] = c.GetTogglePattern().ToggleState == 1
        except Exception:
            pass

    def on_release(self, x: int, y: int) -> None:
        p, self.pending = self.pending, None
        self.read_check()
        if not p or not p.get("ev"):
            return
        # 고해상도 화면(배율 150%·200%)에서는 같은 손떨림도 픽셀 수가 커서 배율만큼 넉넉히 본다
        lim = DRAG_PX * _screen_scale(p["root"])
        dist = max(abs(p["x"] - x), abs(p["y"] - y))
        if dist > lim:
            ev = p["ev"]
            el = ev.get("element") or {}
            if el.get("name") and el.get("type") in CLICKY and dist < lim * 4:
                return   # 버튼·목록 항목을 누르다 조금 움직인 것 → 클릭 그대로
            if ev["type"] == "click":
                left, top, _, _ = rect_of(p["root"])
                ev.update(type="drag", to={"x": x - left, "y": y - top})
                self.log(f"  [{ev['seq']:03d}] → 끌기")
                self.last_click = None

    def on_key(self, vk: int) -> None:
        fg = user32.GetForegroundWindow()
        root = user32.GetAncestor(fg, GA_ROOT) if fg else 0
        if not root or not self.belongs(root):
            return
        if vk == VK_TAB:   # 다음 칸으로: 앞 칸 입력을 마무리하고 새 칸을 지켜봄
            self.flush_input()
            time.sleep(0.08)
            try:
                c = _auto().GetFocusedControl()
                info, target, _ = describe(c)
                self.watch_input(target, info, root, "")
            except Exception:
                pass
            return
        if not self.focus and vk == 0x0D:
            # 클릭 없이 바로 쳐 넣은 칸 (예: 브라우저 새 탭의 주소창은 처음부터 입력 중) — Enter 순간 그 칸의 값을 읽는다.
            # 누른 글자를 가로채는 게 아니라 칸에 들어 있는 값을 읽는 것 (클릭한 칸과 같은 방식, 비밀번호 칸은 저장 안 함)
            try:
                c = _auto().GetFocusedControl()
                info, target, _ = describe(c)
                if target is not None and (info["type"] in ("EditControl", "ComboBoxControl") or info["password"]):
                    self.focus = {"ctrl": target, "info": info, "before": None, "window_title": title_of(root),
                                  "root": root, "shot": ""}
            except Exception:
                pass
            if not self.focus and self.app in BROWSERS:
                # 브라우저 주소창에 치고 Enter → 그 순간 포커스가 추천 목록에 있으면 위에서 못 잡는다 (사용자 제보:
                # 새 탭에서 검색어를 치고 Enter → 매크로는 빈 새 탭에서 Enter만 눌러 다음 단계 링크를 못 찾음) → 주소창 값을 직접 읽는다
                box = find_omnibox(root)
                if box is not None:
                    self.focus = {"ctrl": box, "info": _info(box), "before": None, "window_title": title_of(root),
                                  "root": root, "shot": ""}
        self.flush_input()
        shot = self.shot(root)
        self.add({"type": "key", "key": STEP_KEYS[vk], "window_title": title_of(root), "dialog": root != self.hwnd,
                  "screenshot": shot})

    # --- 반복
    def run(self, control: Path | None = None, max_seconds: float | None = None) -> None:
        mouse_prev = {b: _pressed(vk) for b, vk in MOUSE.items()}
        keys_prev = {vk: _pressed(vk) for vk in (*STEP_KEYS, VK_TAB)}
        last_ctl = 0.0
        t0 = time.time()
        while True:
            if not user32.IsWindow(wintypes.HWND(self.hwnd)):
                self.log("고른 창이 닫혀 녹화를 끝냅니다.")
                break
            if max_seconds and time.time() - t0 > max_seconds:
                break
            if control and time.time() - last_ctl > 0.3:
                last_ctl = time.time()
                try:
                    ctl = json.loads(control.read_text(encoding="utf-8"))
                except Exception:
                    ctl = {}
                if ctl.get("stop"):
                    self.log("[녹화 끝내기]를 눌러 녹화를 끝냅니다.")
                    break
                if bool(ctl.get("pause")) != self.paused:
                    self.paused = bool(ctl.get("pause"))
                    if self.paused:
                        self.flush_input()
                    self.log("⏸ 일시정지 — 이 동안의 클릭은 기록하지 않습니다." if self.paused else "▶ 녹화를 다시 시작합니다.")
            for b, vk in MOUSE.items():
                p = _pressed(vk)
                if p and not mouse_prev[b] and not self.paused:
                    x, y = _cursor()
                    root = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), GA_ROOT)
                    if self.belongs(root):
                        ev = self.on_click(x, y, b, root)
                        self.pending = {"button": b, "x": x, "y": y, "ev": ev, "root": root}
                    else:
                        self.pending = None
                elif not p and mouse_prev[b] and self.pending and self.pending["button"] == b:
                    self.on_release(*_cursor())
                mouse_prev[b] = p
            for vk in keys_prev:
                p = _pressed(vk)
                if p and not keys_prev[vk] and not self.paused:
                    self.on_key(vk)
                keys_prev[vk] = p
            time.sleep(POLL)
        self.flush_input()


def record_window(hwnd: int, name: str, control: Path | None = None, keep_values: bool = False,
                  log: Callable[[str], None] = print, max_seconds: float | None = None,
                  script: Callable[["WindowRecorder"], None] | None = None, activate: bool = True,
                  mask: bool = True) -> Path:
    """고른 창을 녹화하고 녹화 폴더 경로를 돌려준다.

    script: 사람 대신 조작하는 함수 (시험용). activate=False: 창을 앞으로 가져오지 않음 (시험용).
    mask: 🔒 사진 속 개인정보 칸·글자 자동 가리기 (기본 켬)
    """
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        raise ValueError("고른 창이 없습니다. 창 목록을 새로 고친 뒤 다시 고르세요.")
    started = datetime.now()
    rec_id = f"{safe_name(name)}_{started:%Y%m%d_%H%M%S}"
    out_dir = RECORDINGS_DIR / rec_id
    (out_dir / "screenshots").mkdir(parents=True, exist_ok=True)
    rec = WindowRecorder(hwnd, out_dir, keep_values, log, mask)
    log(f"녹화 시작: {rec_id}")
    log(f"고른 창: '{rec.title}' ({rec.app or '프로그램 이름 확인 불가'})")
    log("이 창(과 같은 프로그램의 대화상자)에서 한 클릭만 기록합니다. 다른 창은 찍지 않습니다.")
    log("입력한 값은 " + ("저장합니다 (비밀번호 칸 제외)." if keep_values else "저장하지 않고 '입력함'만 기록합니다."))
    rec.start(activate)
    if script is not None:
        script(rec)
        rec.flush_input()
    else:
        log("작업을 시연하세요. 끝나면 관리 화면의 [■ 녹화 끝내기]를 누르거나 그 창을 닫으세요.")
        rec.run(control, max_seconds)
    if control:
        control.unlink(missing_ok=True)
    meta = {
        "id": rec_id,
        "name": name,
        "kind": "window",
        "app": rec.app,
        "window_title": rec.title,
        "source_file": f"{rec.app} · {rec.title}" if rec.app else rec.title,
        "start_url": "",
        "keep_values": keep_values,
        "started_at": started.isoformat(timespec="seconds"),
        "ended_at": datetime.now().isoformat(timespec="seconds"),
        "event_count": len(rec.events),
        "pii_mask": mask, "pii_masked": rec.masked,
        "events": rec.events,
    }
    (out_dir / "events.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if rec.masked:
        log(f"🔒 사진 속 개인정보 {rec.masked}곳을 자동으로 가렸습니다")
    log(f"녹화 종료: 단계 후보 {len(rec.events)}개 → {out_dir / 'events.json'}")
    return out_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="PC 프로그램 창 녹화 (매뉴얼용)")
    parser.add_argument("--hwnd", type=int, help="녹화할 창 번호")
    parser.add_argument("--name", help="녹화 이름")
    parser.add_argument("--control", help="일시정지·끝내기 제어 파일")
    parser.add_argument("--keep-values", action="store_true", help="입력한 값도 저장 (비밀번호 칸 제외)")
    parser.add_argument("--list", action="store_true", help="녹화할 수 있는 창 목록만 보기")
    parser.add_argument("--no-activate", action="store_true", help="고른 창을 앞으로 가져오지 않음 (시험용)")
    parser.add_argument("--no-mask", action="store_true", help="사진 속 개인정보 자동 가리기 끄기")
    args = parser.parse_args()
    if args.list:
        for w in list_windows():
            print(f"{w['hwnd']:>10}  {w['exe']:<20} {w['title']}")
        return
    if not args.hwnd or not args.name:
        parser.error("--hwnd와 --name이 필요합니다 (창 번호는 --list로 확인)")
    try:
        record_window(args.hwnd, args.name, Path(args.control) if args.control else None, args.keep_values,
                      activate=not args.no_activate, mask=not args.no_mask)
    except ValueError as e:
        print(f"오류: {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
