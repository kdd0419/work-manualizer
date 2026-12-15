"""창 녹화(PC 프로그램) 매크로 실행기.

찾기·누르기 순서 (마우스를 되도록 쓰지 않음):
  1) Windows 접근성(UI Automation)으로 녹화 때 대상을 찾는다: 자동화 id → 이름+종류 → 이름
  2) 찾으면 접근성 동작으로 처리: 버튼·메뉴 = 누르기(Invoke), 체크박스 = 바꾸기(Toggle), 목록·탭 = 고르기(Select),
     입력 칸 = 값 넣기(SetValue). 이런 동작이 없는 대상만 그 위치를 마우스로 누른다.
  3) 이름이 없어 못 찾으면 녹화 때 창 안 위치를 마우스로 누른다 (창 크기·배율이 같아야 맞음 → 결과에 표시).
대화상자 단계는 같은 프로그램의 그 제목 창이 뜰 때까지(최대 8초) 기다렸다가 그 안에서 찾는다 (안 뜨면 본 창에서 찾아 봄).
본 창은 제목이 녹화 때와 달라도(브라우저 등) 같은 프로그램의 가장 큰 창을 쓰고, 그 프로그램이 꺼져 있으면 실행해 본다.
끌기(드래그)는 녹화 때 누른 곳 → 놓은 곳으로 마우스를 끈다. 버튼·목록 항목이 '끌기'로 기록된 것은 누르기로 처리.

사용자와 함께 쓰기: 접근성 동작(누르기·값 넣기·고르기)은 창을 앞으로 가져오지 않고 뒤에서 처리한다.
실제 마우스·키보드가 필요한 단계(위치 누르기·끌기·키·접근성 없는 칸 입력)만 input_turn()으로
  ① 다른 매크로(다른 직원)와 차례를 지키고(이름 있는 잠금) ② 사용자가 잠시 손을 뗄 때까지 기다렸다가
  ③ 그 창을 앞으로 → 동작 → 원래 쓰던 창·마우스 위치로 되돌린다.
"""
import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from .common import (HUMAN_HANDOFF, STOP_HINTS, STOP_REASONS, finish_result, friendly_error, new_result, new_run_dir,
                     save_result, stop_info, wait_decision)

user32 = ctypes.windll.user32
FIND_SEC = 6        # 대상을 찾을 때 기다리는 시간
DIALOG_SEC = 8      # 대화상자가 뜨기를 기다리는 시간
STEP_PAUSE = 0.5    # 단계 사이 화면이 바뀔 시간
IDLE_SEC = 2.0      # 사용자가 이만큼 마우스·키보드에서 손을 떼면 마우스·키보드 단계를 한다
IDLE_MAX = 600      # 이보다 오래 기다려야 하면 멈추고 알린다
INPUT_MUTEX = "Local\\RecMacroAI_DesktopInput"   # 실제 마우스·키보드는 PC에 하나 → 모든 매크로가 차례로
kernel32 = ctypes.windll.kernel32
kernel32.CreateMutexW.restype = wintypes.HANDLE
user32.GetForegroundWindow.restype = wintypes.HWND


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float:
    """사용자가 마지막으로 마우스·키보드를 쓴 뒤 지난 시간(초)."""
    li = _LastInput(ctypes.sizeof(_LastInput), 0)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 999.0
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000


@contextmanager
def input_turn(hwnd: int, log=print, activate: bool = True, wait_idle: bool = True):
    """실제 마우스·키보드를 쓰는 동안: 다른 매크로와 차례 지키기 → 사용자가 손을 뗄 때까지 기다리기 →
    그 창을 앞으로 → (동작) → 원래 앞에 있던 창과 마우스 위치로 되돌리기."""
    mutex = kernel32.CreateMutexW(None, False, INPUT_MUTEX)
    got = kernel32.WaitForSingleObject(mutex, IDLE_MAX * 1000) in (0, 0x80) if mutex else True   # 0x80: 앞 주인이 비정상 종료
    if not got:
        kernel32.CloseHandle(mutex)
        raise StopRun("action_failed", "다른 매크로가 마우스·키보드를 오래 쓰고 있어 차례가 오지 않았습니다")
    prev, pt = None, None
    try:
        if wait_idle and idle_seconds() < IDLE_SEC:
            log("    마우스·키보드가 필요한 단계 — 사용자가 잠시 손을 뗄 때까지 기다립니다")
            end = time.time() + IDLE_MAX
            while idle_seconds() < IDLE_SEC:
                if time.time() > end:
                    raise StopRun("action_failed", "사용자가 계속 PC를 써서 마우스·키보드 단계를 하지 못했습니다")
                time.sleep(0.3)
        prev = user32.GetForegroundWindow()
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        if activate:
            _activate(hwnd)
            time.sleep(0.2)
        yield
    finally:
        try:
            if activate and prev and int(prev) != int(hwnd):
                _activate(prev)   # 사용자가 쓰던 창으로 되돌림
            if pt is not None:
                user32.SetCursorPos(pt.x, pt.y)
        finally:
            if mutex:
                kernel32.ReleaseMutex(mutex)
                kernel32.CloseHandle(mutex)


class StopRun(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _windows_of(app: str) -> list[tuple[int, str]]:
    """그 프로그램(실행 파일 이름)의 보이는 창들 (제목 있는 것)."""
    from recorder.window_record import exe_of, pid_of, title_of
    out: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        try:
            if user32.IsWindowVisible(h):
                t = title_of(h).strip()
                if t and (not app or exe_of(pid_of(h)).lower() == app.lower()):
                    out.append((int(h), t))
        except Exception:
            pass
        return True
    user32.EnumWindows(each, 0)
    return out


_ZW = dict.fromkeys(map(ord, "​‌‍‎‏⁠﻿"))   # 엣지 제목 등에 숨은 보이지 않는 글자


def _norm(t: str) -> str:
    return " ".join(str(t or "").translate(_ZW).split())


def _main_of(wins: list[tuple[int, str]]) -> int:
    """같은 프로그램 창 여럿 중 본 창: 가장 큰 창 (화면 공유 막대·알림 같은 작은 창 말고). 크기가 같으면 앞에 있는 창."""
    from recorder.window_record import rect_of
    best, area = 0, -1
    for h, _ in wins:   # EnumWindows는 앞(위)에 있는 창부터
        try:
            l, t, r, b = rect_of(h)
            a = max(r - l, 0) * max(b - t, 0)
        except Exception:
            a = 0
        if a > area * 1.2:
            best, area = h, a
    return best


def find_window(app: str, title: str, wait: float = 0, any_of_app: bool = False) -> int:
    """제목이 같은 창 → 제목 앞부분이 들어 있는 창 → (any_of_app) 같은 프로그램의 본 창.

    브라우저처럼 보는 화면에 따라 제목이 바뀌는 프로그램은 녹화 때 제목('새 탭 - …')과 실행 때 제목이 다르다.
    그래서 본 창은 제목이 안 맞아도 같은 프로그램 창을 쓴다 (any_of_app). 대화상자는 제목이 맞아야 한다.
    """
    end = time.time() + wait
    want = _norm(title)
    core = want.split(" - ")[0].strip()
    while True:
        wins = [(h, _norm(t)) for h, t in _windows_of(app)]
        for h, t in wins:
            if t == want:
                return h
        for h, t in wins:
            if core and t and (core in t or t in want):
                return h
        if time.time() >= end:
            return _main_of(wins) if any_of_app and app and wins else 0
        time.sleep(0.3)


def _launch(app: str, log) -> int:
    """그 프로그램 창이 하나도 없으면 실행해 본다 (Windows에 등록된 프로그램 이름으로). 창을 찾으면 그 번호."""
    import os
    if not app or _windows_of(app):
        return 0
    try:
        os.startfile(app)   # 엣지·엑셀·메모장처럼 Windows가 아는 프로그램은 이름만으로 켜짐
    except OSError:
        return 0
    log(f"    '{app}' 프로그램이 꺼져 있어 실행했습니다. 창이 뜨기를 기다립니다…")
    end = time.time() + 20
    while time.time() < end:
        wins = _windows_of(app)
        if wins:
            time.sleep(1.5)   # 첫 화면이 그려질 시간
            return _main_of(_windows_of(app)) or wins[0][0]
        time.sleep(0.5)
    return 0


CLICKY = {"ButtonControl", "SplitButtonControl", "MenuItemControl", "TabItemControl", "ListItemControl", "TreeItemControl",
          "HyperlinkControl", "CheckBoxControl", "RadioButtonControl", "DataItemControl"}


def _drag(hwnd: int, w: dict) -> str:
    """끌기: 녹화 때 누른 곳 → 놓은 곳으로 마우스를 끈다 (창 안 좌표, 창 크기·배율이 같아야 맞음)."""
    import uiautomation as auto
    from recorder.window_record import rect_of
    p, to = w.get("point"), w.get("to")
    if not p or not to:
        raise StopRun("unsupported", "끌기 — 놓은 위치가 기록되지 않음 (다시 녹화하세요)")
    left, top, _, _ = rect_of(hwnd)
    auto.DragDrop(left + int(p["x"]), top + int(p["y"]), left + int(to["x"]), top + int(to["y"]), moveSpeed=2, waitTime=0.3)
    return "녹화 때 위치대로 마우스로 끎 (창 크기가 다르면 빗나갈 수 있음)"


def _notify(on_step, ctx: dict, step: dict | None) -> None:
    """on_step 알림 (화면 읽기 실패는 실행에 영향을 주지 않음)."""
    if not on_step:
        return
    try:
        on_step(ctx, step)
    except Exception:
        pass


def _activate(hwnd: int) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
        time.sleep(0.3)
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _give_back_front(prev) -> None:
    """접근성 동작(값 넣기 등)이 그 프로그램 창을 앞으로 끌어왔으면 사용자가 쓰던 창을 다시 앞으로.
    WinForms 같은 사내 프로그램은 값 넣기만 해도 창이 앞으로 나와 사용자의 작업을 가렸다."""
    try:
        now = user32.GetForegroundWindow()
        if not prev or not now or int(now) == int(prev) or not user32.IsWindow(prev):
            return
        if user32.SetForegroundWindow(prev):
            return
        # 앞 창을 바꿀 권한이 없으면 지금 앞 창의 입력 흐름에 잠깐 붙어서 넘긴다
        pid = wintypes.DWORD()
        t_now = user32.GetWindowThreadProcessId(now, ctypes.byref(pid))
        t_me = kernel32.GetCurrentThreadId()
        if user32.AttachThreadInput(t_me, t_now, True):
            try:
                user32.SetForegroundWindow(prev)
            finally:
                user32.AttachThreadInput(t_me, t_now, False)
    except Exception:
        pass


def find_control(hwnd: int, el: dict):
    """녹화 때 대상을 창 안에서 찾는다. (컨트롤, 찾은 방법) 또는 (None, '')."""
    import uiautomation as auto
    win = auto.ControlFromHandle(hwnd)
    if win is None:
        return None, ""
    ctype = getattr(auto.ControlType, el.get("type", ""), None) if el.get("type") else None
    tries = []
    aid = str(el.get("automation_id") or "")
    if aid and not aid.isdigit():   # 숫자뿐인 id는 프로그램을 켤 때마다 바뀌는 창 번호라 쓰지 않음
        tries.append(("자동화 id", {"AutomationId": aid}))
    if el.get("name") and ctype:
        tries.append(("이름+종류", {"Name": el["name"], "ControlType": ctype}))
    if el.get("name"):
        tries.append(("이름", {"Name": el["name"]}))
    end = time.time() + FIND_SEC
    while tries:
        for how, cond in tries:
            c = win.Control(searchDepth=25, **cond)
            if c.Exists(0, 0):
                return c, how
        if time.time() >= end:
            break
        time.sleep(0.3)
    return None, ""


def _press(c, kind: str, hwnd: int = 0, log=print, activate: bool = True) -> str:
    """접근성 동작으로 누른다 (창을 앞으로 가져오지 않음). 그런 동작이 없으면 차례를 받아 마우스로. 쓴 방법을 돌려줌."""
    import uiautomation as auto
    if kind == "click":
        for pid, fn, label in ((auto.PatternId.InvokePattern, lambda p: p.Invoke(), "누르기"),
                               (auto.PatternId.TogglePattern, lambda p: p.Toggle(), "바꾸기"),
                               (auto.PatternId.SelectionItemPattern, lambda p: p.Select(), "고르기"),
                               (auto.PatternId.ExpandCollapsePattern, lambda p: p.Expand(), "펼치기")):
            try:
                p = c.GetPattern(pid)
                if p is not None:
                    prev = user32.GetForegroundWindow()
                    fn(p)
                    _give_back_front(prev)
                    return label
            except Exception:
                continue
    if kind not in ("click", "double_click", "right_click"):
        raise StopRun("unsupported", "끌기(드래그)")
    with input_turn(hwnd, log, activate):
        {"click": c.Click, "double_click": c.DoubleClick, "right_click": c.RightClick}[kind](simulateMove=False)
    return {"click": "마우스 클릭", "double_click": "마우스 더블클릭", "right_click": "마우스 오른쪽 클릭"}[kind]


def _check_state(c) -> bool | None:
    """체크박스의 지금 상태 (체크됨 True / 해제 False). 체크박스가 아니면 None."""
    import uiautomation as auto
    try:
        if c.ControlTypeName != "CheckBoxControl":
            return None
        p = c.GetPattern(auto.PatternId.TogglePattern)
        return None if p is None else p.ToggleState == 1
    except Exception:
        return None


def _type(c, value: str, hwnd: int = 0, log=print, activate: bool = True) -> str:
    """값 넣기(접근성, 뒤에서) → 안 되면 차례를 받아 키보드로 입력."""
    import uiautomation as auto
    try:
        p = c.GetPattern(auto.PatternId.ValuePattern)
        if p is not None:
            prev = user32.GetForegroundWindow()
            p.SetValue(value)
            _give_back_front(prev)
            return "값 넣기"
    except Exception:
        pass
    esc = value.replace("{", "{{}").replace("}", "{}}") if "{" in value or "}" in value else value
    with input_turn(hwnd, log, activate):
        c.SetFocus()
        c.SendKeys("{Ctrl}a", waitTime=0.05)
        c.SendKeys(esc, interval=0.01, waitTime=0.1)
    return "키보드 입력"


def _click_point(hwnd: int, point: dict, kind: str, log=print, activate: bool = True) -> str:
    """이름 없는 대상: 녹화 때 창 안 위치를 마우스로 누른다 (차례를 받아서)."""
    import uiautomation as auto
    from recorder.window_record import rect_of
    if kind not in ("click", "double_click", "right_click"):
        raise StopRun("unsupported", "끌기(드래그)")
    with input_turn(hwnd, log, activate):
        left, top, _, _ = rect_of(hwnd)
        x, y = left + int(point["x"]), top + int(point["y"])
        {"click": auto.Click, "double_click": auto.DoubleClick, "right_click": auto.RightClick}[kind](x, y)
    return "녹화 때 위치를 마우스로 누름 (창 크기가 다르면 빗나갈 수 있음)"


def _shot(hwnd: int, run_dir: Path, n: int) -> str:
    from recorder.excel_com import grab_window, save_jpeg
    img = grab_window(hwnd, allow_screen=True) if hwnd else None
    if img is None:
        return ""
    rel = f"fail_step{n:03d}.jpg"
    try:
        save_jpeg(img, run_dir / rel)
        return rel
    except Exception:
        return ""


def run_window_macro(macro: dict, macro_path, values: dict, render, log: Callable[[str], None] = print,
                     activate: bool = True, control: Path | None = None, allow_changes: bool = True,
                     confirm: Callable[[dict], bool] | None = None, on_step: Callable | None = None,
                     fix: Callable | None = None) -> dict:
    """창 녹화 매크로 실행 (웹·엑셀 매크로와 같은 result.json 형식). activate=False: 창을 앞으로 가져오지 않음(시험용).

    데이터 변경 단계(changes_data): confirm(step)이 True거나 allow_changes일 때만 실행, 아니면 그 직전에 멈춘다.
    on_step({"hwnd", "control"}, step): 누르기·입력 직전 (창 열기는 창을 찾은 뒤), 끝에 step=None — 지금 화면 읽기용.
    fix(hwnd, step, 찾은 컨트롤): 누르기·입력 직전에 부른다. {"element", "target", "value"}를 돌려주면 그 대상으로 바꿔 실행.
    """
    import uiautomation as auto  # noqa: F401  (없으면 여기서 바로 알림)
    from recorder.excel_com import set_dpi_aware
    set_dpi_aware()
    run_dir = new_run_dir(macro["id"])
    result = new_result("macro", str(macro_path), run_dir)
    result.update(kind="window", version="창", total=len(macro["steps"]))
    result["variables"] = {k: ("***" if "비밀번호" in k else v) for k, v in values.items()}
    app, main_title = macro.get("app", ""), macro.get("window_title", "")
    main = 0
    for step in macro["steps"]:
        n, action = step["step"], step["action"]
        w = step.get("window") or {}
        value = render(step.get("value", ""), values)
        rec = {"step": n, "action": action, "target": step["target"],
               "value": "***" if w.get("password") else value, "status": "성공", "message": ""}
        if step.get("skip"):
            rec.update(status="건너뜀", message="매크로 고치기에서 건너뛰도록 설정")
            result["steps"].append(rec)
            log(f"[{n:02d}] 건너뜀 {action} {step['target']}")
            continue
        while True:   # 실패하면 (control이 있을 때) 창을 둔 채 사람의 결정을 기다려 다시 하거나 건너뛴다
            rec = {"step": n, "action": action, "target": step["target"],
                   "value": "***" if w.get("password") else value, "status": "성공", "message": ""}
            hwnd = 0
            detail = ""
            try:
                if action == "대기":
                    time.sleep(min(max(float(value or 1), 0), 120))
                    rec["message"] = f"{value or 1}초 기다림"
                elif action == "창 열기" or not main or not user32.IsWindow(main):
                    main = find_window(app, main_title or w.get("title", ""), wait=3, any_of_app=True) or _launch(app, log)
                    if not main:
                        raise StopRun("window_missing", f"'{_norm(main_title)}' ({app}) — 그 프로그램이 켜져 있지 않습니다")
                    if user32.IsIconic(main):   # 최소화돼 있으면 앞으로 가져오지 않고 펼치기만 (사용자 작업을 가리지 않게)
                        user32.ShowWindow(main, 4)   # SW_SHOWNOACTIVATE
                        time.sleep(0.4)
                    hwnd = main
                    rec["message"] = "창 찾음"
                    if action == "창 열기":
                        _notify(on_step, {"hwnd": main, "control": None}, step)
                if action not in ("대기", "창 열기") and step.get("changes_data"):
                    ok = confirm(step) if confirm else allow_changes
                    if not ok:
                        if on_step:   # 멈추기 전 화면도 남긴다 (매뉴얼 사진용)
                            _notify(on_step, {"hwnd": main, "control": find_control(main, w.get("element") or {})[0]}, step)
                        raise StopRun("user_declined", f"{n}단계({step['target']}) 실행 취소")
                if action not in ("대기", "창 열기"):
                    hwnd = main
                    el = w.get("element") or {}
                    if w.get("dialog") and w.get("title"):
                        dlg = find_window(app, w["title"], wait=DIALOG_SEC)
                        if dlg:
                            hwnd = dlg
                        elif not el.get("name"):
                            raise StopRun("window_missing", f"대화상자 '{_norm(w['title'])}'")
                        # 대화상자가 안 떠도 이름 있는 대상이면 본 창에서 찾아 본다 (같은 프로그램의 다른 창으로 기록된 경우)
                    kind = w.get("kind") or {"클릭": "click", "더블클릭": "double_click", "오른쪽 클릭": "right_click",
                                             "끌기": "drag", "입력": "input", "키 누르기": "key"}.get(action, "click")
                    if kind == "drag" and el.get("name") and el.get("type") in CLICKY:
                        kind = "click"   # 버튼·목록 항목을 누르다 손이 조금 움직여 '끌기'로 기록된 것 → 누르기로
                    if kind == "drag":
                        with input_turn(hwnd, log, activate):
                            rec["message"] = _drag(hwnd, w)
                    elif kind == "key":
                        with input_turn(hwnd, log, activate):
                            auto.SendKeys("{" + (w.get("key") or "Enter") + "}", waitTime=0.1)
                        rec["message"] = f"{w.get('key') or 'Enter'} 키"
                    else:
                        c, how = find_control(hwnd, w.get("element") or {})
                        if fix:   # 말로 고치기: 없어졌거나 바뀐 항목을 지금 화면에 맞춰 바꾼다
                            ch = fix(hwnd, step, c)
                            if ch:
                                w["element"] = ch["element"]
                                step["target"] = ch.get("target") or step["target"]
                                if ch.get("value") is not None:
                                    step["value"] = value = str(ch["value"])
                                rec.update(target=step["target"], value=value)
                                c, how = find_control(hwnd, w["element"])
                        _notify(on_step, {"hwnd": hwnd, "control": c}, step)
                        if kind == "input":
                            if c is None:
                                raise StopRun("element_not_found", step["target"])
                            rec["message"] = f"({how}로 찾음) {_type(c, value, hwnd, log, activate)}"
                        elif c is not None and kind == "click" and _check_state(c) is not None \
                                and w.get("checked") is not None and _check_state(c) == bool(w["checked"]):
                            # 체크박스가 이미 녹화 때 상태 → 누르지 않음 (누르면 반대로 바뀜)
                            rec["message"] = f"({how}로 찾음) 이미 {'체크됨' if w['checked'] else '해제됨'} — 그대로 둠"
                        elif c is not None:
                            rec["message"] = f"({how}로 찾음) {_press(c, kind, hwnd, log, activate)}"
                        elif w.get("point") and not (w.get("element") or {}).get("name"):
                            rec["message"] = _click_point(hwnd, w["point"], kind, log, activate)
                        else:
                            raise StopRun("element_not_found", step["target"])
                if step.get("wait_after"):
                    time.sleep(min(max(float(step["wait_after"]), 0), 120))
                time.sleep(STEP_PAUSE)
            except StopRun as e:
                rec.update(status="실패", reason=e.code, message=f"{STOP_REASONS.get(e.code, '')} [{e.detail}]")
            except Exception as e:
                rec.update(status="실패", reason="action_failed", message=f"{STOP_REASONS['action_failed']} {friendly_error(e)}")
                detail = str(e)
            if rec["status"] == "실패":
                rec["screenshot"] = _shot(hwnd or main, run_dir, n)
                if control:
                    decision = wait_decision(control, run_dir, stop_info(step, rec, rec["reason"], detail), log)
                    if decision == "retry":
                        log(f"[{n:02d}] ↻ 같은 단계를 다시 시도합니다")
                        main = 0 if action == "창 열기" else main
                        continue
                    if decision == "skip":
                        rec.update(status="건너뜀", message=rec["message"] + " → 사람이 처리하고 건너뜀")
                        rec.pop("reason", None)
                        break
                result["stop"] = stop_info(step, rec, rec["reason"], detail)
                result.update(stopped_at=n, stop_reason=rec["reason"],
                              stop_message=f"{n}단계 '{result['stop']['description']}'에서 멈춤: {rec['message']} → "
                                           f"{STOP_HINTS.get(rec['reason'], HUMAN_HANDOFF)}")
            break
        result["steps"].append(rec)
        log(f"[{n:02d}] {rec['status']:<2} {action:<5} {step['target']} {rec['message']}")
        if rec["status"] == "실패":
            log(f"\n⛔ {n}단계에서 멈췄습니다: {rec['message']}")
            break
    else:
        if main:
            _notify(on_step, {"hwnd": main, "control": None}, None)   # 마지막 화면
    finish_result(result)
    save_result(run_dir, result)
    log(f"총 {result['total']}단계 중 {result['succeeded']}단계 성공 → {run_dir / 'result.json'}")
    return result
