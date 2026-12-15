"""Excel 연동 공통 도구 (pywin32 COM). 엑셀 녹화기와 엑셀 매크로 실행기가 함께 쓴다.

- Excel 켜기/끄기 (사용자가 켜 둔 Excel과 섞이지 않게 별도 프로세스로 띄움)
- 시트 상태 읽기 (셀 수식·값, 필터 조건, 필터로 보이는 행)
- Excel 창 캡처 (다른 창에 가려져 있어도 캡처되는 PrintWindow 사용)
- 수식 범위 자동 확장 (녹화 파일과 실행 파일의 행 수가 다를 때)
"""
import ctypes
import re
from datetime import datetime
from pathlib import Path

# Excel 상수
XL_VISIBLE = 12            # xlCellTypeVisible
XL_FORMULAS = -4123        # xlCellTypeFormulas
XL_ERRORS = 16             # xlErrors
XL_FILTER_VALUES = 7       # xlFilterValues
XL_AND, XL_OR = 1, 2
XL_A1, XL_R1C1 = 1, -4150
XLSX_FORMAT = 51           # xlOpenXMLWorkbook

# 사용자가 셀을 편집 중이거나 Excel이 바쁠 때 나는 오류 (잠시 뒤 다시 시도하면 됨)
BUSY_CODES = {-2147418111, -2147417846, -2146777998}


class ExcelBusy(Exception):
    """Excel이 바빠서 지금은 읽을 수 없음."""


def com_code(e: Exception) -> int | None:
    """COM 오류의 HRESULT 코드."""
    try:
        return e.args[0]
    except Exception:
        return None


def is_busy(e: Exception) -> bool:
    return com_code(e) in BUSY_CODES


def start_excel(visible: bool = True):
    """새 Excel 프로세스를 띄운다 (사용자가 열어 둔 Excel 창과 분리)."""
    import pythoncom
    import win32com.client as wc
    pythoncom.CoInitialize()
    xl = wc.DispatchEx("Excel.Application")
    xl.Visible = visible
    xl.DisplayAlerts = False
    return xl


def norm(x):
    """COM에서 읽은 값을 비교하기 쉬운 형태로 (1.0 → 1, None → '', 날짜 → '2026-08-24').

    날짜 칸을 Value2로 읽으면 46258 같은 '날짜 일련번호'가 나와 매뉴얼에 숫자로 적혔다 → Range.Value(날짜형)로 읽고 글자로 바꾼다.
    """
    if x is None:
        return ""
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d") if (x.hour, x.minute, x.second) == (0, 0, 0) else x.strftime("%Y-%m-%d %H:%M")
    if isinstance(x, float) and x.is_integer():
        return int(x)
    return x


def _grid(raw, nrows: int, ncols: int) -> list[list]:
    """Range.Formula/Value2 결과(스칼라 또는 튜플)를 2차원 리스트로."""
    if nrows == 1 and ncols == 1:
        return [[norm(raw)]]
    return [[norm(c) for c in row] for row in raw]


def col_letter(n: int) -> str:
    """1 → A, 27 → AA"""
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def last_data_row(grid: list[list]) -> int:
    """값이 있는 마지막 행 번호 (1부터). 빈 시트면 0."""
    for i in range(len(grid) - 1, -1, -1):
        if any(c != "" for c in grid[i]):
            return i + 1
    return 0


def last_data_col(grid: list[list]) -> int:
    """값이 있는 마지막 열 번호 (1부터)."""
    n = 0
    for row in grid:
        for j in range(len(row) - 1, -1, -1):
            if row[j] != "":
                n = max(n, j + 1)
                break
    return n


def read_filters(ws) -> dict[int, dict]:
    """자동 필터 조건 {열 번호: 조건}. 필터가 없으면 {}."""
    if not ws.AutoFilterMode:
        return {}
    af = ws.AutoFilter
    col0 = af.Range.Column
    out = {}
    for i in range(1, af.Filters.Count + 1):
        flt = af.Filters(i)
        if not flt.On:
            continue
        op = flt.Operator
        c1 = flt.Criteria1
        c2 = None
        if op in (XL_AND, XL_OR):
            try:
                c2 = flt.Criteria2
            except Exception:
                c2 = None
        out[col0 + i - 1] = criteria_to_cond(op, c1, c2)
    return out


def _strip_eq(v) -> str:
    v = str(v)
    return v[1:] if v.startswith("=") else v


def criteria_to_cond(op: int, c1, c2) -> dict:
    """Excel 필터 조건 → 사람이 읽기 쉬운 조건.

    값 목록(=A 또는 =B …)이면 {"type": "values", "values": [...]}, 그 밖(>=100 등)은 원래 조건 그대로.
    """
    items = list(c1) if isinstance(c1, (tuple, list)) else [c1]
    if op == XL_OR and c2 is not None:
        items.append(c2)
    is_values = op in (0, XL_OR, XL_FILTER_VALUES) and all(
        isinstance(v, str) and v.startswith("=") and not v.startswith("=*") for v in items)
    if is_values:
        return {"type": "values", "values": [_strip_eq(v) for v in items]}
    return {"type": "raw", "operator": op, "c1": c1 if not isinstance(c1, tuple) else list(c1), "c2": c2}


def visible_rows(ws, last_row: int) -> list[int] | None:
    """필터로 보이는 데이터 행 번호 목록. 필터가 아무것도 숨기지 않으면 None."""
    if last_row < 2 or not ws.FilterMode:
        return None
    try:
        rng = ws.Range(ws.Cells(2, 1), ws.Cells(last_row, 1)).SpecialCells(XL_VISIBLE)
    except Exception:
        return []   # 보이는 행이 하나도 없음
    rows = []
    for k in range(1, rng.Areas.Count + 1):
        a = rng.Areas(k)
        rows += list(range(a.Row, a.Row + a.Rows.Count))
    return rows


def read_sheet(ws) -> dict:
    """시트 하나의 상태: 수식(A1/R1C1), 값, 필터, 보이는 행."""
    ur = ws.UsedRange
    nrows = ur.Row + ur.Rows.Count - 1
    ncols = ur.Column + ur.Columns.Count - 1
    rng = ws.Range(ws.Cells(1, 1), ws.Cells(nrows, ncols))
    f = _grid(rng.Formula, nrows, ncols)
    last_r, last_c = last_data_row(f), last_data_col(f)
    f = [row[:last_c] for row in f[:last_r]]
    if last_r and last_c:
        rng = ws.Range(ws.Cells(1, 1), ws.Cells(last_r, last_c))
        r1c1 = _grid(rng.FormulaR1C1, last_r, last_c)
        raw_v = rng.Value   # Value2가 아니라 Value: 날짜 칸이 날짜로 옴
        v = _grid(raw_v, last_r, last_c)
    else:
        r1c1, v, raw_v = [], [], None
    # 여러 번 나눠 읽는 사이에 사용자가 고치면 수식·값이 서로 다른 순간의 것이 됨 → 다시 읽어 확인
    if last_r and last_c:
        again = _grid(ws.Range(ws.Cells(1, 1), ws.Cells(last_r, last_c)).Formula, last_r, last_c)
        ur2 = ws.UsedRange
        if again != f or len(v) != last_r or ur2.Row + ur2.Rows.Count - 1 != nrows:
            raise ExcelBusy()
        # 날짜를 직접 친 칸: Formula는 '46258'(일련번호)라서 날짜 글자로 바꿔 둔다 (매뉴얼·다시 실행 모두 날짜로)
        rows = raw_v if isinstance(raw_v, tuple) else ((raw_v,),)
        for i, row in enumerate(rows):
            for j, x in enumerate(row):
                if isinstance(x, datetime) and not str(f[i][j]).startswith("="):
                    f[i][j] = v[i][j]
    return {"name": ws.Name, "f": f, "r1c1": r1c1, "v": v, "last_row": last_r, "last_col": last_c,
            "filters": read_filters(ws), "visible": visible_rows(ws, last_r)}


def snapshot(wb) -> dict:
    """통합 문서 전체 상태. Excel이 바쁘면 ExcelBusy."""
    try:
        sheets = [read_sheet(ws) for ws in wb.Worksheets]
        active = wb.ActiveSheet.Name
    except ExcelBusy:
        raise
    except Exception as e:
        if is_busy(e):
            raise ExcelBusy() from e
        raise
    return {"sheets": {s["name"]: s for s in sheets}, "order": [s["name"] for s in sheets], "active": active}


def headers(sheet: dict) -> list[str]:
    """1행(머리글) 글자 목록."""
    return [str(c) for c in sheet["f"][0]] if sheet["f"] else []


def sort_table(ws, col: int, desc: bool = False) -> None:
    """1행이 머리글인 표 전체를 한 열 기준으로 정렬한다 (Excel '데이터 → 정렬'과 같음)."""
    ur = ws.UsedRange
    last_r = ur.Row + ur.Rows.Count - 1
    last_c = ur.Column + ur.Columns.Count - 1
    rng = ws.Range(ws.Cells(1, 1), ws.Cells(last_r, last_c))
    s = ws.Sort
    s.SortFields.Clear()
    s.SortFields.Add(ws.Range(ws.Cells(2, col), ws.Cells(last_r, col)), 0, 2 if desc else 1)
    s.SetRange(rng)
    s.Header = 1   # xlYes: 1행은 머리글
    s.Apply()


# ------------------------------------------------------------------ 화면 캡처

_dpi_set = False


def set_dpi_aware() -> None:
    """화면 배율(125%, 150%)에서도 창 위치·크기를 실제 화소로 읽도록 (한 번만)."""
    global _dpi_set
    if not _dpi_set:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        _dpi_set = True


def dpi_scale(hwnd: int) -> float:
    """화면 배율을 모르는 옛 프로그램 창의 배율 (모니터 배율 ÷ 창이 아는 배율). 보통 프로그램은 1.

    이런 창은 PrintWindow로 찍으면 원래(100%) 크기로 그려지므로, 사진을 잘라 내고 클릭 위치도 이 값으로 나눠야 한다.
    """
    try:
        u = ctypes.windll.user32
        win_dpi = u.GetDpiForWindow(hwnd)
        mon = u.MonitorFromWindow(hwnd, 2)   # MONITOR_DEFAULTTONEAREST
        x, y = ctypes.c_uint(), ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(x), ctypes.byref(y))
        return x.value / win_dpi if win_dpi and x.value else 1.0
    except Exception:
        return 1.0


def _print_window(hwnd: int, w: int, h: int, flag: int):
    import win32gui
    import win32ui
    from PIL import Image
    hdc = win32gui.GetWindowDC(hwnd)
    mfc = win32ui.CreateDCFromHandle(hdc)
    sdc = mfc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc, w, h)
    sdc.SelectObject(bmp)
    ctypes.windll.user32.PrintWindow(hwnd, sdc.GetSafeHdc(), flag)
    info = bmp.GetInfo()
    img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    win32gui.DeleteObject(bmp.GetHandle())
    sdc.DeleteDC()
    mfc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hdc)
    return img


def _is_front(hwnd: int) -> bool:
    """그 창(또는 그 창의 대화상자)이 지금 맨 앞 창인지."""
    u = ctypes.windll.user32
    u.GetAncestor.restype = ctypes.c_void_p
    fg = u.GetForegroundWindow()
    if not fg:
        return False
    root = u.GetAncestor(ctypes.c_void_p(fg), 2) or fg   # GA_ROOT
    return int(root) == int(hwnd) or int(fg) == int(hwnd)


def is_blank(img) -> bool:
    """거의 한 색(검은 화면·흰 화면)인 사진 — 캡처 실패로 본다."""
    lo, hi = img.convert("L").getextrema()
    return hi - lo < 12


def grab_window(hwnd: int, allow_screen: bool = True):
    """창 하나의 화면을 PIL 이미지로 (다른 창에 가려져 있어도 그 창만 찍힘). 실패하면 None.

    PrintWindow가 그래픽 가속·창 상태에 따라 **검은 화면**을 돌려줄 때가 있다 (예전 Excel 녹화 사진이 통째로 검게 나온 원인).
    그러면 ① 다른 방식(flag 0)으로 다시 찍고 ② 그래도 안 되면 allow_screen일 때 그 창이 놓인 화면 영역을 복사한다
    (사용자가 그 창에서 작업 중이라 앞에 있는 경우).
    """
    import win32gui
    set_dpi_aware()
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = right - left, bottom - top
        if w <= 0 or h <= 0:
            return None
        img = _print_window(hwnd, w, h, 2)   # 2 = PW_RENDERFULLCONTENT
        if is_blank(img):
            img = _print_window(hwnd, w, h, 0)
        if is_blank(img) and allow_screen and _is_front(hwnd):   # 맨 앞일 때만 — 위에 겹친 다른 창(메신저 등)이 찍히지 않게
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
            return None if is_blank(img) else img   # 화면 영역 그대로라 배율 보정이 필요 없음
        if is_blank(img):
            return None
        s = dpi_scale(hwnd)
        if s > 1.01:   # 옛 프로그램: 왼쪽 위에 100% 크기로만 그려짐 → 그 부분만
            img = img.crop((0, 0, max(1, round(w / s)), max(1, round(h / s))))
        return img
    except Exception:
        return None


def crop_sheet(img):
    """Excel 창 사진에서 데이터가 있는 부분만 남긴다 (오른쪽·아래 빈 칸을 잘라 칸이 크게 보이게).

    리본(위쪽 메뉴)은 남기고, 표 영역(창 높이 30%~92%, 좌우 끝 제외)에서 글자(어두운 점)가 있는 가장 오른쪽·아래까지 +여백.
    판단이 애매하면(창이 작아 리본이 표 영역까지 내려온 경우 등) 거의 자르지 않게 된다 — 최소 절반 크기는 남긴다.
    """
    W, H = img.size
    if W < 400 or H < 300:
        return img
    x0, x1, y0, y1 = int(W * 0.03), int(W * 0.96), int(H * 0.30), int(H * 0.92)
    dark = img.convert("L").crop((x0, y0, x1, y1)).point(lambda v: 255 if v < 110 else 0)
    box = dark.getbbox()
    if not box:
        return img
    right = min(W, max(x0 + box[2] + int(W * 0.05), int(W * 0.5)))
    bottom = min(H, max(y0 + box[3] + int(H * 0.06), int(H * 0.5)))
    return img.crop((0, 0, right, bottom)) if (right < W * 0.95 or bottom < H * 0.95) else img


def save_jpeg(img, path: Path, max_width: int = 1600, quality: int = 70) -> None:
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=quality)


def capture_window(hwnd: int, path: Path, max_width: int = 1600, quality: int = 70, crop: bool = False) -> bool:
    """창 하나를 캡처해 JPEG로 저장한다 (다른 창에 가려져 있어도 됨). crop=True: 데이터 부분만 (엑셀 녹화)."""
    img = grab_window(hwnd)
    if img is None:
        return False
    try:
        if crop:
            img = crop_sheet(img)
        save_jpeg(img, path, max_width, quality)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ 수식 범위 자동 확장

_CELL = r"\$?[A-Z]{1,3}\$?\d+"
_REF = re.compile(
    r"(?P<sheet>(?:'[^']+'|[^\s'!:=(),+\-*/&<>^%\"{};]+)!)?"
    rf"(?<![A-Za-z0-9_.])(?P<a>{_CELL})(?::(?P<b>{_CELL}))?(?![\d(A-Za-z_])")
_CELL_PARTS = re.compile(r"(\$?[A-Z]{1,3})(\$?)(\d+)")


def adjust_formula(formula: str, cur_sheet: str, rec_last: dict[str, int], new_last: dict[str, int]) -> str:
    """수식 안의 셀 참조 중 '녹화 때 마지막 데이터 행 이후'를 실행 파일의 행 수에 맞게 옮긴다.

    예) 녹화 파일 37행, 실행 파일 45행:  =SUM(F2:F37) → =SUM(F2:F45),  거래내역!E2:E61 → 거래내역!E2:E73
    마지막 행보다 위(머리글, 2행 등)를 가리키는 참조는 그대로 둔다.
    """
    if not isinstance(formula, str) or not formula.startswith("="):
        return formula
    parts = formula.split('"')
    for i in range(0, len(parts), 2):   # 큰따옴표 안의 글자는 건드리지 않음
        def fix(m: re.Match) -> str:
            sheet = (m.group("sheet") or "")[:-1].strip("'") or cur_sheet
            L, N = rec_last.get(sheet), new_last.get(sheet)

            def cell(ref: str) -> str:
                c, dollar, r = _CELL_PARTS.fullmatch(ref).groups()
                r = int(r)
                if L and N and L >= 2 and r >= L:
                    r += N - L
                return f"{c}{dollar}{r}"
            out = f"{m.group('sheet') or ''}{cell(m.group('a'))}"
            return out + (f":{cell(m.group('b'))}" if m.group("b") else "")
        parts[i] = _REF.sub(fix, parts[i])
    return '"'.join(parts)


_R1C1_CELL = r"R(?:\[-?\d+\]|\d+)?C(?:\[-?\d+\]|\d+)?"
_R1C1_REF = re.compile(
    r"(?P<sheet>(?:'[^']+'|[^\s'!:=(),+\-*/&<>^%\"{};]+)!)?"
    rf"(?<![A-Za-z0-9_.])(?P<a>{_R1C1_CELL})(?::(?P<b>{_R1C1_CELL}))?(?![A-Za-z0-9_(])")
_R1C1_ROW = re.compile(r"^R(\d+)")


def adjust_r1c1(formula: str, cur_sheet: str, rec_last: dict[str, int], new_last: dict[str, int]) -> str:
    """R1C1 수식의 '절대 행 번호'(R37C6 같은)만 adjust_formula와 같은 규칙으로 옮긴다.

    상대 참조(RC[-5], R[-1]C)는 행마다 알아서 맞춰지므로 그대로 둔다. 열 채우기에 쓴다.
    """
    if not isinstance(formula, str) or not formula.startswith("="):
        return formula
    parts = formula.split('"')
    for i in range(0, len(parts), 2):
        def fix(m: re.Match) -> str:
            sheet = (m.group("sheet") or "")[:-1].strip("'") or cur_sheet
            L, N = rec_last.get(sheet), new_last.get(sheet)

            def cell(ref: str) -> str:
                rm = _R1C1_ROW.match(ref)
                if not rm or not (L and N and L >= 2):
                    return ref
                r = int(rm.group(1))
                return f"R{r + (N - L) if r >= L else r}{ref[rm.end():]}"
            out = f"{m.group('sheet') or ''}{cell(m.group('a'))}"
            return out + (f":{cell(m.group('b'))}" if m.group("b") else "")
        parts[i] = _R1C1_REF.sub(fix, parts[i])
    return '"'.join(parts)


def sheet_last_row(ws) -> int:
    """값이 있는 마지막 행 번호 (머리글만 있으면 1)."""
    ur = ws.UsedRange
    nrows = ur.Row + ur.Rows.Count - 1
    ncols = ur.Column + ur.Columns.Count - 1
    return last_data_row(_grid(ws.Range(ws.Cells(1, 1), ws.Cells(nrows, ncols)).Formula, nrows, ncols))


def sheet_last_col(ws) -> int:
    """1행(머리글)에서 값이 있는 마지막 열 번호."""
    ur = ws.UsedRange
    ncols = ur.Column + ur.Columns.Count - 1
    row = _grid(ws.Range(ws.Cells(1, 1), ws.Cells(1, ncols)).Formula, 1, ncols)
    return last_data_col(row)


def formula_errors(ws) -> str:
    """수식 오류(#DIV/0!, #N/A, #REF! …)가 있는 칸 주소. 없으면 ''."""
    try:
        rng = ws.UsedRange.SpecialCells(XL_FORMULAS, XL_ERRORS)
    except Exception:   # 오류 칸이 없으면 Excel이 예외를 냄
        return ""
    return address(rng)


def address(rng) -> str:
    """'$A$1:$B$2' → 'A1:B2' (pywin32에서는 Address에 인자를 줄 수 없어 $만 뺀다)."""
    return str(rng.Address).replace("$", "")


def cond_text(cond: dict) -> str:
    """필터·삭제 조건을 화면에 보여 줄 글자로."""
    if cond.get("type") == "values":
        return ", ".join(v if v != "" else "(빈 칸)" for v in cond["values"])
    c1, c2 = cond.get("c1"), cond.get("c2")
    joiner = {XL_AND: " 그리고 ", XL_OR: " 또는 "}.get(cond.get("operator"), " ")
    return f"{c1}{joiner + str(c2) if c2 else ''}"
