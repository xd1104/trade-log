# -*- coding: utf-8 -*-
"""
【研究部週報】發到面板與手機右上角的信件（2026-12-09 Benson 同意）。

研究部每週六由排程 AI 產生一份週報（格式正本：tick-research/DESK.md 第五節），
跟【交易分析師】週報放在**同一個信件匣**：沒讀過有標示、任一邊讀過兩邊都消失。

做法（改動最小）：存到 analyst 的同一個 reports/，檔名 `desk-<ISO 週>.json`；
列表、全文、讀過、手機同步、加密快照全部走 analyst.py 原本那一套（id 帶 desk- 前綴，不會跟分析師互蓋）。

⛔ 跟分析師不同：**不套用 analyst.BANNED**（研究本來就會寫勝率、期望值）。
   但一樣要擋：空內容、太長（手機要看得完）、週次格式錯、欄位打錯（不認得的欄位直接擋，不靜靜丟掉）。
⛔ 報告檔在 analyst/ 底下 ⇒ 整個 gitignore（repo 是公開的）；手機全文走 monitor_push 的加密 analyst.json。

輸入 JSON（AI 寫）：
{
  "week": "2026-W50",                       可省略 ⇒ 今天所在的 ISO 週
  "title": "研究部第 1 週（2026-12-12）",
  "push": "本週推進：1 個題目過關、0 個結案",
  "items": [{"topic": "投信轉倉跨月價差", "dir": "②", "from": 1, "to": 2, "result": "一句話結果"}],
                                            from／to：0～4（點子／現象／回測／模擬／真單）或 "x"（結案）
  "decide": ["要你決定的事", ...],          可空
  "next": "下週要做（一行）",
  "board": {"active": 2, "sim": 4, "real": 0, "closed": 1}
}
"""
import re
from datetime import date, datetime
from pathlib import Path

import analyst as A

GATES = {0: "點子", 1: "現象", 2: "回測", 3: "模擬", 4: "真單", "x": "結案"}
BOARD = (("active", "進行中"), ("sim", "模擬"), ("real", "真單"), ("closed", "結案"))
KEYS = {"week", "title", "push", "items", "decide", "next", "board"}
ITEM_KEYS = {"topic", "dir", "from", "to", "result"}
# 手機看得完：每欄字數上限＋全部加起來的上限
LIM = {"title": 40, "push": 60, "next": 80, "topic": 30, "dir": 6, "result": 80, "decide": 100}
MAX_ITEMS = 6
MAX_DECIDE = 3
MAX_TOTAL = 800
_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")


def _s(x):
    return isinstance(x, str) and x.strip() != ""


def _gate(v):
    """⇒ 0～4 或 "x"；認不得 ⇒ None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int) and v in GATES:
        return v
    if isinstance(v, str):
        t = v.strip().lower()
        if t in ("x", "✖", "結案"):
            return "x"
        if t in ("0", "1", "2", "3", "4"):
            return int(t)
    return None


def gate_word(g):
    return "結案" if g == "x" else "第 %d 關 %s" % (g, GATES[g])


def _week_ok(wk):
    m = _WEEK_RE.match(str(wk or ""))
    if not m:
        return False
    try:
        date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        return False
    return True


def validate(rep):
    """⇒ 錯誤清單（空的＝過）。⛔ 過不了就不發佈（不猜、不自動修）。"""
    if not isinstance(rep, dict):
        return ["週報不是一個物件"]
    errs = []
    extra = sorted(set(rep) - KEYS)
    if extra:
        errs.append("不認得的欄位：%s（只收 %s）" % ("、".join(extra), "、".join(sorted(KEYS))))
    if "week" in rep and not _week_ok(rep.get("week")):
        errs.append("week 格式要像 2026-W50（ISO 週）")
    total = 0
    for k in ("title", "push", "next"):
        v = rep.get(k)
        if not _s(v):
            errs.append("%s 是空的" % k)
        elif len(v) > LIM[k]:
            errs.append("%s 太長（%d 字，上限 %d）" % (k, len(v), LIM[k]))
        if isinstance(v, str):
            total += len(v)
    items = rep.get("items")
    if not isinstance(items, list) or not items:
        errs.append("items 至少要一個題目")
        items = []
    if len(items) > MAX_ITEMS:
        errs.append("items 最多 %d 個（現在 %d 個）" % (MAX_ITEMS, len(items)))
    for i, it in enumerate(items):
        p = "items[%d]" % i
        if not isinstance(it, dict):
            errs.append(p + " 不是物件")
            continue
        ex = sorted(set(it) - ITEM_KEYS)
        if ex:
            errs.append("%s 不認得的欄位：%s" % (p, "、".join(ex)))
        for k in ("topic", "result"):
            v = it.get(k)
            if not _s(v):
                errs.append("%s.%s 是空的" % (p, k))
            elif len(v) > LIM[k]:
                errs.append("%s.%s 太長（%d 字，上限 %d）" % (p, k, len(v), LIM[k]))
            if isinstance(v, str):
                total += len(v)
        if it.get("dir") is not None and (not isinstance(it["dir"], str) or len(it["dir"]) > LIM["dir"]):
            errs.append("%s.dir 要是短字串（例如 ②）" % p)
        for k in ("from", "to"):
            if _gate(it.get(k)) is None:
                errs.append("%s.%s 要是 0～4 或 x（結案）" % (p, k))
    dec = rep.get("decide", [])
    if dec is None:
        dec = []
    if not isinstance(dec, list):
        errs.append("decide 要是清單（沒有就給 []）")
        dec = []
    if len(dec) > MAX_DECIDE:
        errs.append("decide 最多 %d 件（現在 %d 件）" % (MAX_DECIDE, len(dec)))
    for i, d in enumerate(dec):
        if not _s(d):
            errs.append("decide[%d] 是空的" % i)
        elif len(d) > LIM["decide"]:
            errs.append("decide[%d] 太長（%d 字，上限 %d）" % (i, len(d), LIM["decide"]))
        if isinstance(d, str):
            total += len(d)
    b = rep.get("board")
    if not isinstance(b, dict):
        errs.append("board 要有 active、sim、real、closed 四個數字")
    else:
        for k, _w in BOARD:
            v = b.get(k)
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                errs.append("board.%s 要是 ≥ 0 的整數" % k)
        ex = sorted(set(b) - {k for k, _w in BOARD})
        if ex:
            errs.append("board 不認得的欄位：%s" % "、".join(ex))
    if total > MAX_TOTAL:
        errs.append("整份太長（%d 字，上限 %d；手機要看得完）" % (total, MAX_TOTAL))
    return errs


def publish(rep, reports_dir=None, today=None):
    """驗 → 存成一封信（id ＝ desk-<ISO 週>）。⇒ (ok, 錯誤清單 或 檔案路徑)。
    同一週重發 ⇒ 覆蓋、made_at 變新 ⇒ 兩邊都變回未讀（analyst._is_read 的規則）。"""
    errs = validate(rep)
    if errs:
        return False, errs
    wk = rep.get("week") or A.week_id(today or date.today())
    y, w = (int(x) for x in _WEEK_RE.match(wk).groups())
    mon, fri = A.week_range(date.fromisocalendar(y, w, 1))
    items = []
    for it in rep["items"]:
        g0, g1 = _gate(it["from"]), _gate(it["to"])
        items.append({"topic": it["topic"].strip(), "dir": (it.get("dir") or "").strip(),
                      "from": g0, "to": g1, "from_word": gate_word(g0), "to_word": gate_word(g1),
                      "result": it["result"].strip()})
    out = {"id": A.DESK_PREFIX + wk, "kind": "desk", "week": wk,
           "range": "%s～%s" % (mon.strftime("%m/%d"), fri.strftime("%m/%d")),
           "made_at": datetime.now().isoformat(timespec="seconds"),
           "title": rep["title"].strip(), "push": rep["push"].strip(), "items": items,
           "decide": [d.strip() for d in (rep.get("decide") or [])], "next": rep["next"].strip(),
           "board": {k: rep["board"][k] for k, _w in BOARD}}
    p = (reports_dir or A.REPORTS_DIR) / (out["id"] + ".json")
    A._write_json(p, out)
    return True, str(p)


def main(argv=None):
    """
    python desk_mail.py check <週報.json>     ⇒ 只檢查（過不了就列出原因）
    python desk_mail.py publish <週報.json>   ⇒ 檢查＋存成一封信（同一週重發 ⇒ 覆蓋、變回未讀）
    """
    import json
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(argv) < 2 or argv[0] not in ("check", "publish"):
        print(main.__doc__)
        return 2
    try:
        rep = json.loads(Path(argv[1]).read_text(encoding="utf-8-sig"))
    except Exception as e:
        print("⛔ 讀不到 %s：%s" % (argv[1], e))
        return 1
    if argv[0] == "check":
        errs = validate(rep)
        print("\n".join(["⛔ " + e for e in errs]) if errs else "✅ 檢查通過")
        return 1 if errs else 0
    ok, out = publish(rep)
    if not ok:
        print("\n".join("⛔ " + e for e in out))
        return 1
    print("✅ 已發佈：%s" % out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
