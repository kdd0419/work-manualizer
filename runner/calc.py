"""계산 도구 상자 (1-B): 수집한 표에 정해진 계산만 조합해서 적용한다.

AI는 계산 코드를 만들지 않는다. 아래 도구(op)를 고르고 순서를 정한 '계산 계획(JSON)'만 만든다.
코드는 계획을 검사(validate)하고, 사람이 읽을 문장(describe)으로 결재받은 뒤, 정확하게 계산(run)한다.

표 = 행 목록 [{열 이름: 값}, ...]. 숫자처럼 보이는 글자("1,234", "+5.2%", "1.2만", "3억", "₩12,000")는 숫자로 읽는다.

도구 목록 (OPS)
  filter       조건 거르기        {"op":"filter","column":"증감률","cmp":"between","value":[-3,3]}
  derive       새 열 계산         {"op":"derive","as":"건수증가율","fn":"pct_change","new":"이번달건수","old":"지난달건수"}
  period_stat  기간별 통계(시계열) {"op":"period_stat","by":"부서","date":"날짜","column":"처리건수","stat":"mean","days":[30,0],"as":"최근1달평균"}
  sort         정렬              {"op":"sort","by":"건수증가율","desc":true}
  top          상위 N개          {"op":"top","n":20}
  select       열 고르기          {"op":"select","columns":["부서","증감률"]}
  rename       열 이름 바꾸기     {"op":"rename","map":{"금액":"결제금액"}}
  dedupe       중복 행 빼기       {"op":"dedupe","by":["문서번호"]}
  join         다른 표와 합치기    {"op":"join","table":"표이름","on":"부서"}
  append       표 이어 붙이기      {"op":"append","tables":["A시장","B시장"],"source_as":"출처"}   (지금 표 아래에 다른 표들의 행을 붙임)
  group        묶음 통계          {"op":"group","by":["상품"],"stats":[{"column":"가격","stat":"mean","as":"평균가격"}]}
  pivot        가로 비교표         {"op":"pivot","index":"상품","columns":"출처","values":"가격","stat":"mean"}
"""
import json
import math
import re
from datetime import date, datetime, timedelta

CMPS = {">=": "이상", "<=": "이하", ">": "초과", "<": "미만", "==": "같음", "!=": "다름",
        "between": "사이", "contains": "포함", "not_contains": "미포함", "in": "중 하나", "not_in": "중 어느 것도 아님"}
FNS = {
    "pct_change": ("증가율(%)", ("new", "old")),   # (new-old)/old*100
    "diff": ("차이", ("a", "b")),                  # a-b
    "ratio": ("비율", ("a", "b")),                 # a/b
    "abs": ("절댓값", ("a",)),
    "mul": ("곱", ("a", "b")),
    "add": ("합", ("a", "b")),
}
STATS = {"mean": "평균", "sum": "합계", "min": "최솟값", "max": "최댓값", "first": "처음 값", "last": "마지막 값", "count": "개수"}
OPS = ("filter", "derive", "period_stat", "sort", "top", "select", "rename", "dedupe", "join", "append", "group", "pivot")
UNITS = {"조": 1e12, "억": 1e8, "만": 1e4, "천": 1e3, "k": 1e3, "K": 1e3, "M": 1e6, "B": 1e9}


class CalcError(ValueError):
    pass


# ------------------------------------------------------------------ 숫자·날짜 읽기

def num(v):
    """'1,234' '+5.2%' '-3.1%' '1.2만' '3억 2,000만' '₩12,000' '12,000원' → 숫자. 숫자가 아니면 None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if isinstance(v, float) and math.isnan(v) else v
    s = str(v).strip().replace(",", "").replace("₩", "").replace("$", "").replace(" ", "")
    s = re.sub(r"(원|주|%|배|회|건)$", "", s)
    if not s or s in ("-", "+"):
        return None
    if re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else f
    # 한국식 단위가 섞인 수: 3억2000만, 1.2만, 12.5K
    total, rest = 0.0, s
    sign = -1 if rest.startswith("-") else 1
    rest = rest.lstrip("+-")
    for m in re.finditer(r"(\d+(?:\.\d+)?)([조억만천kKMB]?)", rest):
        total += float(m.group(1)) * UNITS.get(m.group(2), 1)
    if re.fullmatch(r"(\d+(?:\.\d+)?[조억만천kKMB]?)+", rest):
        return sign * total
    return None


def to_date(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d."):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    m = re.match(r"(\d{4})[.\-/년 ]+(\d{1,2})[.\-/월 ]+(\d{1,2})", s)
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


# ------------------------------------------------------------------ 검사·설명

def _cols(rows: list[dict]) -> list[str]:
    seen: dict[str, None] = {}
    for r in rows[:200]:
        for k in r:
            seen.setdefault(k, None)
    return list(seen)


def normalize(plan) -> list:
    """AI가 조금 다른 모양으로 쓴 계획을 표준 모양({"op": ..., ...})으로 맞춘다.
    예: {"filter": {...}} / {"tool": "filter", ...} / {"type": "filter", "args": {...}} / 계획 하나만 dict로."""
    if isinstance(plan, dict):
        plan = plan.get("plan") if isinstance(plan.get("plan"), list) else [plan]
    out = []
    for st in plan if isinstance(plan, list) else []:
        if not isinstance(st, dict):
            out.append(st)
            continue
        st = dict(st)
        if "op" not in st:
            for k in ("tool", "type", "name", "action", "operation"):
                if st.get(k) in OPS:
                    st["op"] = st.pop(k)
                    break
            else:
                key = next((k for k in st if k in OPS), None)
                if key and isinstance(st[key], dict):
                    st = {"op": key, **st[key]}
        for k in ("args", "params", "arguments"):
            if isinstance(st.get(k), dict):
                st = {**st.pop(k), **st}
        if st.get("op") == "filter" and isinstance(st.get("value"), list) and st.get("cmp") in ("==", "="):
            st["cmp"] = "in"
        out.append(st)
    return out


def validate(plan: list[dict], columns: list[str], tables: dict | None = None) -> list[str]:
    """계획에 쓴 도구·열 이름이 맞는지 미리 검사. 문제 목록(비어 있으면 통과)."""
    problems, cols = [], list(columns)
    if not isinstance(plan, list) or not plan:
        return ["계산 계획이 비어 있습니다."]
    for i, st in enumerate(plan, 1):
        op = st.get("op") if isinstance(st, dict) else None
        where = f"{i}번째 계산"
        if op not in OPS:
            problems.append(f"{where}: 'op'에 도구 이름이 없습니다 (받은 내용: {json.dumps(st, ensure_ascii=False)[:120]}). "
                            f'예: {{"op": "filter", "column": "국가", "cmp": "in", "value": ["A", "B"]}}')
            continue
        need = lambda c: c in cols or problems.append(f"{where}: '{c}' 열이 없습니다 (있는 열: {', '.join(cols)})")  # noqa: E731
        if op == "filter":
            need(st.get("column"))
            if st.get("cmp") not in CMPS:
                problems.append(f"{where}: 비교 방법 '{st.get('cmp')}'를 모릅니다 ({', '.join(CMPS)})")
            if st.get("cmp") == "between" and not (isinstance(st.get("value"), list) and len(st["value"]) == 2):
                problems.append(f"{where}: '사이'는 [최소, 최대] 두 값이 필요합니다")
        elif op == "derive":
            fn = st.get("fn")
            if fn not in FNS:
                problems.append(f"{where}: 계산 '{fn}'을(를) 모릅니다 ({', '.join(FNS)})")
            else:
                for arg in FNS[fn][1]:
                    need(st.get(arg))
            if not st.get("as"):
                problems.append(f"{where}: 새 열 이름(as)이 없습니다")
            cols.append(st.get("as") or "")
        elif op == "period_stat":
            need(st.get("by"))
            need(st.get("date"))
            for one in _stats_of(st):
                need(one.get("column"))
                if one.get("stat") not in STATS:
                    problems.append(f"{where}: 통계 '{one.get('stat')}'를 모릅니다 ({', '.join(STATS)})")
                d = one.get("days")
                if not (isinstance(d, list) and len(d) == 2 and all(isinstance(x, (int, float)) for x in d) and d[0] >= d[1]):
                    problems.append(f"{where}: 기간(days)은 [며칠 전부터, 며칠 전까지] 예: [30, 0]")
                if not one.get("as"):
                    problems.append(f"{where}: 결과 열 이름(as)이 없습니다")
            cols = [st.get("by"), *[one.get("as") or "" for one in _stats_of(st)]]   # 결과: 묶음 기준 + 통계 열들
        elif op == "sort":
            need(st.get("by"))
        elif op == "top":
            if not isinstance(st.get("n"), int) or st["n"] < 1:
                problems.append(f"{where}: 상위 개수(n)는 1 이상의 정수")
        elif op == "select":
            for c in st.get("columns") or []:
                need(c)
            cols = list(st.get("columns") or [])
        elif op == "rename":
            for a, b in (st.get("map") or {}).items():
                need(a)
                cols = [b if c == a else c for c in cols]
        elif op == "dedupe":
            for c in st.get("by") or []:
                need(c)
        elif op == "join":
            other = (tables or {}).get(st.get("table"))
            if other is None:
                problems.append(f"{where}: 합칠 표 '{st.get('table')}'가 없습니다")
            else:
                need(st.get("on"))
                if st.get("on") not in _cols(other):
                    problems.append(f"{where}: 합칠 표에 '{st.get('on')}' 열이 없습니다")
                cols += [c for c in _cols(other) if c not in cols]
        elif op == "append":
            names = st.get("tables") or []
            if not names:
                problems.append(f"{where}: 이어 붙일 표(tables)가 없습니다")
            for nm in names:
                if nm not in (tables or {}):
                    problems.append(f"{where}: 이어 붙일 표 '{nm}'가 없습니다 (있는 표: {', '.join(tables or {}) or '없음'})")
                else:
                    cols += [c for c in _cols(tables[nm]) if c not in cols]
            if st.get("source_as"):
                cols.append(st["source_as"])
        elif op == "group":
            for c in st.get("by") or []:
                need(c)
            if not st.get("by"):
                problems.append(f"{where}: 묶을 기준(by)이 없습니다")
            for one in st.get("stats") or []:
                need(one.get("column"))
                if one.get("stat") not in STATS:
                    problems.append(f"{where}: 통계 '{one.get('stat')}'를 모릅니다 ({', '.join(STATS)})")
            cols = list(st.get("by") or []) + [one.get("as") or "" for one in st.get("stats") or []]
        elif op == "pivot":
            for k in ("index", "columns", "values"):
                need(st.get(k))
            if st.get("stat", "mean") not in STATS:
                problems.append(f"{where}: 통계 '{st.get('stat')}'를 모릅니다")
            cols = [st.get("index")]   # 나머지 열은 데이터에 따라 정해짐
    return problems


def _stats_of(st: dict) -> list[dict]:
    """period_stat은 통계 하나(column·stat·days·as) 또는 여러 개("stats": [...])를 받는다."""
    if isinstance(st.get("stats"), list):
        return [s for s in st["stats"] if isinstance(s, dict)]
    return [{k: st.get(k) for k in ("column", "stat", "days", "as")}]


def _v(x) -> str:
    return f"{x[0]} ~ {x[1]}" if isinstance(x, list) else str(x)


def describe(plan: list[dict]) -> list[str]:
    """결재용: 계산 계획을 사람이 읽는 문장으로."""
    out = []
    for st in plan:
        op = st.get("op")
        if op == "filter":
            v = ", ".join(map(str, st["value"])) if st["cmp"] in ("in", "not_in") and isinstance(st["value"], list) else _v(st["value"])
            out.append(f"'{st['column']}' 값이 {v} {CMPS.get(st['cmp'], st['cmp'])}인 행만 남깁니다")
        elif op == "derive":
            name, args = FNS[st["fn"]]
            if st["fn"] == "pct_change":
                out.append(f"'{st['as']}' = ('{st['new']}' − '{st['old']}') ÷ '{st['old']}' × 100 (%)")
            else:
                out.append(f"'{st['as']}' = {name}({', '.join(repr(st[a]) for a in args)})")
        elif op == "period_stat":
            for one in _stats_of(st):
                d0, d1 = one["days"]
                span = f"최근 {d0}일" if d1 == 0 else f"{d0}일 전 ~ {d1}일 전"
                out.append(f"'{st['by']}'별로 {span} '{one['column']}' {STATS[one['stat']]} → '{one['as']}'")
        elif op == "sort":
            out.append(f"'{st['by']}' {'큰' if st.get('desc') else '작은'} 순서로 정렬합니다")
        elif op == "top":
            out.append(f"위에서 {st['n']}개만 남깁니다")
        elif op == "select":
            out.append(f"열 {', '.join(st['columns'])}만 남깁니다")
        elif op == "rename":
            out.append("열 이름 변경: " + ", ".join(f"'{a}' → '{b}'" for a, b in st["map"].items()))
        elif op == "dedupe":
            out.append(f"{', '.join(st.get('by') or ['모든 열'])}이(가) 같은 중복 행을 뺍니다")
        elif op == "join":
            out.append(f"'{st['table']}' 표를 '{st['on']}' 기준으로 합칩니다")
        elif op == "append":
            out.append(f"{', '.join(repr(t) for t in st['tables'])} 표의 행을 아래에 이어 붙입니다"
                       + (f" (어느 표에서 왔는지 '{st['source_as']}' 열에 표시)" if st.get("source_as") else ""))
        elif op == "group":
            stats = ", ".join(f"'{s['column']}' {STATS[s['stat']]} → '{s['as']}'" for s in st.get("stats") or [])
            out.append(f"{', '.join(st['by'])}별로 묶어 {stats or '개수를 셉니다'}")
        elif op == "pivot":
            out.append(f"'{st['index']}'을(를) 줄로, '{st['columns']}'을(를) 칸으로 놓고 '{st['values']}' "
                       f"{STATS[st.get('stat', 'mean')]}을(를) 채운 비교표를 만듭니다")
    return out


# ------------------------------------------------------------------ 계산

def _cmp(x, cmp: str, val) -> bool:
    if cmp in ("in", "not_in"):
        opts = val if isinstance(val, list) else [val]
        hit = any(str(x).strip() == str(o).strip() or (num(x) is not None and num(x) == num(o)) for o in opts)
        return hit if cmp == "in" else not hit
    if cmp in ("contains", "not_contains"):
        hit = str(val) in str(x or "")
        return hit if cmp == "contains" else not hit
    a = num(x)
    if cmp == "between":
        lo, hi = num(val[0]), num(val[1])
        return a is not None and lo <= a <= hi
    b = num(val)
    if a is None or b is None:   # 숫자가 아니면 글자로 비교 (같음/다름만)
        return {"==": str(x) == str(val), "!=": str(x) != str(val)}.get(cmp, False)
    return {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b, "==": a == b, "!=": a != b}[cmp]


def _fn(fn: str, st: dict, r: dict):
    g = lambda k: num(r.get(st[k]))  # noqa: E731
    try:
        if fn == "pct_change":
            new, old = g("new"), g("old")
            return None if new is None or not old else round((new - old) / abs(old) * 100, 4)
        if fn == "diff":
            return g("a") - g("b")
        if fn == "ratio":
            return None if not g("b") else round(g("a") / g("b"), 6)
        if fn == "abs":
            return abs(g("a"))
        if fn == "mul":
            return g("a") * g("b")
        if fn == "add":
            return g("a") + g("b")
    except TypeError:   # 빈 값
        return None


def _stat(vals: list, stat: str):
    nums = [n for n in (num(v) for v in vals) if n is not None]
    if stat == "count":
        return len(vals)
    if stat in ("first", "last"):
        return vals[0] if stat == "first" else vals[-1] if vals else None
    if not nums:
        return None
    return {"mean": round(sum(nums) / len(nums), 4), "sum": sum(nums), "min": min(nums), "max": max(nums)}[stat]


def run(plan: list[dict], rows: list[dict], tables: dict | None = None, today: date | None = None) -> list[dict]:
    """계획대로 계산한 새 표를 돌려준다. 시작 전에 검사하고, 문제가 있으면 CalcError."""
    plan = normalize(plan)
    problems = validate(plan, _cols(rows), tables)
    if problems:
        raise CalcError("\n".join(problems))
    today = today or date.today()
    rows = [dict(r) for r in rows]
    for st in plan:
        op = st["op"]
        if op == "filter":
            rows = [r for r in rows if _cmp(r.get(st["column"]), st["cmp"], st["value"])]
        elif op == "derive":
            for r in rows:
                r[st["as"]] = _fn(st["fn"], st, r)
        elif op == "period_stat":
            keys = list(dict.fromkeys(r.get(st["by"]) for r in rows))
            ordered = sorted(rows, key=lambda r: to_date(r.get(st["date"])) or date.min)
            out = {k: {st["by"]: k} for k in keys}
            for one in _stats_of(st):
                d0, d1 = one["days"]
                start, end = today - timedelta(days=d0), today - timedelta(days=d1)
                groups: dict = {}
                for r in ordered:
                    d = to_date(r.get(st["date"]))
                    if d and start <= d <= end:
                        groups.setdefault(r.get(st["by"]), []).append(r.get(one["column"]))
                for k in keys:
                    out[k][one["as"]] = _stat(groups.get(k, []), one["stat"])
            rows = list(out.values())
        elif op == "sort":
            key = st["by"]
            have = [r for r in rows if num(r.get(key)) is not None]
            none = [r for r in rows if num(r.get(key)) is None]
            rows = sorted(have, key=lambda r: num(r[key]), reverse=bool(st.get("desc"))) + none
        elif op == "top":
            rows = rows[: st["n"]]
        elif op == "select":
            rows = [{c: r.get(c) for c in st["columns"]} for r in rows]
        elif op == "rename":
            rows = [{st["map"].get(k, k): v for k, v in r.items()} for r in rows]
        elif op == "dedupe":
            seen, out = set(), []
            for r in rows:
                key = tuple(str(r.get(c)) for c in (st.get("by") or sorted(r)))
                if key not in seen:
                    seen.add(key)
                    out.append(r)
            rows = out
        elif op == "join":
            other = {str(r.get(st["on"])): r for r in tables[st["table"]]}
            rows = [{**other.get(str(r.get(st["on"])), {}), **r} for r in rows if str(r.get(st["on"])) in other]
        elif op == "append":
            src = st.get("source_as")
            base = st.get("self_name")   # 지금 표의 이름 (출처 표시용, 없으면 '기준')
            if src:
                rows = [{**r, src: r.get(src) or base or "기준"} for r in rows]
            for nm in st["tables"]:
                rows += [{**r, **({src: nm} if src else {})} for r in tables[nm]]
        elif op == "group":
            groups: dict = {}
            for r in rows:
                groups.setdefault(tuple(str(r.get(c)) for c in st["by"]), []).append(r)
            rows = [{**dict(zip(st["by"], key)),
                     **{s["as"]: _stat([r.get(s["column"]) for r in grp], s["stat"]) for s in st.get("stats") or []},
                     **({} if st.get("stats") else {"개수": len(grp)})}
                    for key, grp in groups.items()]
        elif op == "pivot":
            idx, col, val, stat = st["index"], st["columns"], st["values"], st.get("stat", "mean")
            heads = list(dict.fromkeys(str(r.get(col)) for r in rows))
            cells: dict = {}
            for r in rows:
                cells.setdefault(str(r.get(idx)), {}).setdefault(str(r.get(col)), []).append(r.get(val))
            rows = [{idx: k, **{h: _stat(v.get(h, []), stat) if v.get(h) else None for h in heads}} for k, v in cells.items()]
    return rows


def save_xlsx(rows: list[dict], path, title: str = "결과") -> None:
    """결과 표를 엑셀 파일로 (첫 줄 머리글)."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    cols = _cols(rows)
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c) for c in cols])
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = max(10, min(40, len(str(c)) * 2 + 4))
    wb.save(path)


# ------------------------------------------------------------------ 스스로 확인 (python -m runner.calc)

def _selftest() -> None:
    assert num("1,234") == 1234 and num("+5.2%") == 5.2 and num("-3.1%") == -3.1
    assert num("1.2만") == 12000 and num("3억2,000만") == 320000000 and num("₩12,000") == 12000
    assert num("12,000원") == 12000 and num("abc") is None and num("") is None
    # 예시: 최근 30일 처리 건수가 이전 30일보다 100% 이상 늘었는데, 같은 기간 단가 변동은 ±3% 이내인 부서
    today = date(2026, 11, 27)
    series = []
    for name, v_old, v_new, p_old, p_new in (("총무팀", 100, 250, 1000, 1010), ("인사팀", 100, 150, 1000, 1005),
                                             ("재무팀", 100, 300, 1000, 1200)):
        for d in range(60, 0, -1):
            series.append({"부서": name, "날짜": (today - timedelta(days=d)).isoformat(),
                           "처리건수": f"{(v_new if d <= 30 else v_old):,}", "단가": f"{(p_new if d <= 30 else p_old):,}원"})
    plan = [{"op": "period_stat", "by": "부서", "date": "날짜", "stats": [
                {"column": "처리건수", "stat": "mean", "days": [30, 0], "as": "최근"},
                {"column": "처리건수", "stat": "mean", "days": [60, 31], "as": "이전"},
                {"column": "단가", "stat": "last", "days": [30, 0], "as": "현재단가"},
                {"column": "단가", "stat": "last", "days": [60, 31], "as": "이전단가"}]},
            {"op": "derive", "as": "건수증가율", "fn": "pct_change", "new": "최근", "old": "이전"},
            {"op": "derive", "as": "단가변동률", "fn": "pct_change", "new": "현재단가", "old": "이전단가"},
            {"op": "filter", "column": "건수증가율", "cmp": ">=", "value": 100},
            {"op": "filter", "column": "단가변동률", "cmp": "between", "value": [-3, 3]},
            {"op": "sort", "by": "건수증가율", "desc": True}]
    out = run(plan, series, today=today)
    assert [r["부서"] for r in out] == ["총무팀"], out
    assert out[0]["건수증가율"] == 150.0 and out[0]["단가변동률"] == 1.0, out
    assert validate([{"op": "filter", "column": "없는열", "cmp": ">=", "value": 1}], ["부서"])
    assert validate([{"op": "hack"}], ["부서"])
    # 여러 곳의 표 이어 붙이기 → 품목별 가로 비교표 → 가장 싼 곳 찾기
    a = [{"품목": "A4용지", "가격": "5,000원"}, {"품목": "토너", "가격": "30,000원"}]
    b = [{"품목": "A4용지", "가격": "4,500원"}, {"품목": "토너", "가격": "32,000원"}]
    c = [{"품목": "A4용지", "가격": "4,800원"}]
    plan2 = [{"op": "append", "tables": ["B몰", "C몰"], "source_as": "구매처", "self_name": "A몰"},
             {"op": "pivot", "index": "품목", "columns": "구매처", "values": "가격", "stat": "min"}]
    piv = run(plan2, a, {"B몰": b, "C몰": c})
    assert piv == [{"품목": "A4용지", "A몰": 5000, "B몰": 4500, "C몰": 4800},
                   {"품목": "토너", "A몰": 30000, "B몰": 32000, "C몰": None}], piv
    grp = run([{"op": "append", "tables": ["B몰"], "source_as": "구매처"},
               {"op": "group", "by": ["품목"], "stats": [{"column": "가격", "stat": "min", "as": "최저가"}]}], a, {"B몰": b})
    assert grp == [{"품목": "A4용지", "최저가": 4500}, {"품목": "토너", "최저가": 30000}], grp
    print("비교표:", piv, "\n설명:", describe(plan2))
    print("계산 계획 설명:")
    for line in describe(plan):
        print("  -", line)
    print("결과:", out)
    print("계산 도구 상자 자체 확인 통과")


if __name__ == "__main__":
    _selftest()
