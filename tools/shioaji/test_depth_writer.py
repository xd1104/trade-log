# -*- coding: utf-8 -*-
"""
研究用全天五檔（depth_writer.py ＋ live_panel 的接線）離線測試 —— 不連永豐、不碰真的 depth_logs/。

守的東西：
  ① push() 只 append：磁碟再慢也拖不到 on_bidask；壞掉的報價物件不會丟例外
  ② 格式：陣列列、價格／量轉成數字；夜盤過午夜分到下一天的檔；一定是 append
  ③ 佇列滿了留痕跡，不是安靜地少
  ④ 壓縮：只壓「以前的日子、沒開著、超過 1 小時沒動」的；壓完解得回原樣才刪原檔
  ⑤ ⛔⛔ 接線：大台／選擇權的五檔絕對不可以進 Today（停損看的價）
  ⑥ depth_subscribe：挑近月大台＋最近到期（> 今天）價平上下 10 個履約價 × 買賣權；出錯不往外丟
  ⑦ ⭐ 2026-12-12 週選：最近到期（> 今天）那一組、價平附近 10 個 × 買賣權、只訂 BidAsk；
     ⛔⛔ 週選代碼一個都不准進 Today；找不到／出錯不影響其他；退訂會一起退；不多問快照；畫面分開算
"""
import ast
import datetime as dt
import gzip
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8")

import depth_writer as DW

FAIL = 0


def chk(name, got, want):
    global FAIL
    ok = got == want
    if not ok:
        FAIL += 1
    print(("  ✅ " if ok else "  ❌ ") + name + ("" if ok else "：拿到 %r，要 %r" % (got, want)))


class BA:
    def __init__(self, code, ts, px=100.0):
        self.code, self.datetime = code, ts
        self.bid_price = [Decimal(str(px - i)) for i in range(5)]
        self.bid_volume = [i + 1 for i in range(5)]
        self.ask_price = [Decimal(str(px + 1 + i)) for i in range(5)]
        self.ask_volume = [10 + i for i in range(5)]


def lines(p):
    return [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


tmp = pathlib.Path(tempfile.mkdtemp(prefix="depthtest-"))
try:
    # ================================================================ ①
    print("\n=== ① push() 只 append，不碰磁碟、不丟例外 ===")
    w = DW.DepthWriter(tmp / "a", flush_every=3600, log=lambda m: None)   # 寫檔執行緒不跑
    ts = dt.datetime(2026, 9, 29, 9, 0, 0, 123000)
    t0 = time.perf_counter()
    for i in range(20000):
        w.push(BA("TXFJ6", ts))
    per = (time.perf_counter() - t0) / 20000 * 1e3
    chk("  單筆 < 0.05ms（實際 %.4fms）" % per, per < 0.05, True)
    chk("  還沒寫任何檔（push 不碰磁碟）", (tmp / "a").exists(), False)
    w.push(object())                       # 沒有任何欄位的怪東西
    w.push(None)
    chk("  壞掉的報價物件不丟例外、不進佇列", len(w._q), 20000)

    # ================================================================ ②
    print("\n=== ② 格式、跨午夜分檔、append ===")
    w = DW.DepthWriter(tmp / "b", log=lambda m: None)
    w.push(BA("TXO33900J6", dt.datetime(2026, 9, 29, 23, 59, 59, 999000), px=250.5))
    w.push(BA("TMFJ6", dt.datetime(2026, 9, 30, 0, 0, 0, 1000)))
    w.stop()
    f1, f2 = tmp / "b" / "2026-09-29.jsonl", tmp / "b" / "2026-09-30.jsonl"
    chk("  夜盤過午夜分成兩個檔", (f1.exists(), f2.exists()), (True, True))
    L = lines(f1)
    chk("  第一列是檔頭", json.loads(L[0])["k"], "h")
    row = json.loads(L[1])
    chk("  資料列是陣列", row, ["TXO33900J6", "23:59:59.999", [250.5, 249.5, 248.5, 247.5, 246.5],
                             [1, 2, 3, 4, 5], [251.5, 252.5, 253.5, 254.5, 255.5], [10, 11, 12, 13, 14]])
    chk("  整數價格不帶 .0", json.loads(lines(f2)[1])[2][0], 100)
    w = DW.DepthWriter(tmp / "b", log=lambda m: None)
    w.push(BA("TMFJ6", dt.datetime(2026, 9, 30, 0, 0, 5)))
    w.stop()
    chk("  重啟是接著寫（2 檔頭＋2 資料）", len(lines(f2)), 4)
    chk("  今天每個合約的筆數", w.stats()["by_code"], {"TMFJ6": 1})

    # ================================================================ ③
    print("\n=== ③ 佇列滿了留痕跡 ===")
    msgs = []
    w = DW.DepthWriter(tmp / "c", max_queue=3, flush_every=3600, log=msgs.append)
    for i in range(5):
        w.push(BA("TXFJ6", ts))
    chk("  丟了 2 筆", w.dropped, 2)
    w._safe_drain()
    w._close()
    L = lines(tmp / "c" / "2026-09-29.jsonl")
    mark = [json.loads(l) for l in L if l.startswith("{") and json.loads(l)["k"] == "x"]
    chk("  檔案裡有痕跡列 n=2", [m["n"] for m in mark], [2])
    chk("  主控台有警告", any("丟掉 2 筆" in m for m in msgs), True)

    # ================================================================ ④
    print("\n=== ④ 壓縮寫完的那幾天 ===")
    d = tmp / "d"
    d.mkdir()
    old = d / "2026-09-24.jsonl"
    old.write_text('{"k":"h"}\n["TXFJ6","09:00:00.000",[1],[1],[2],[1]]\n', encoding="utf-8")
    fresh = d / "2026-09-25.jsonl"
    fresh.write_text("x\n", encoding="utf-8")
    today = d / "2026-09-29.jsonl"
    today.write_text("y\n", encoding="utf-8")
    past = time.time() - 7200
    os.utime(old, (past, past))
    os.utime(today, (past, past))
    w = DW.DepthWriter(d, log=lambda m: None, today_fn=lambda: dt.date(2026, 9, 29))
    n = w.compress_old()
    chk("  只壓了 1 個", n, 1)
    chk("  舊的壓成 .gz、原檔刪掉", (old.exists(), (d / "2026-09-24.jsonl.gz").exists()), (False, True))
    chk("  解得回原樣", gzip.decompress((d / "2026-09-24.jsonl.gz").read_bytes()).decode("utf-8").count("\n"), 2)
    chk("  剛動過的不壓", fresh.exists(), True)
    chk("  今天的不壓", today.exists(), True)
    old.write_bytes(b"again\n")        # 同一天被重啟又寫了一段（用位元組：Windows 的 write_text 會換成 CRLF）
    os.utime(old, (past, past))
    w.compress_old()
    chk("  同一天第二段接在 .gz 後面", gzip.decompress((d / "2026-09-24.jsonl.gz").read_bytes())
        .decode("utf-8").endswith("again\n"), True)

    # ================================================================ ⑤
    print("\n=== ⑤ ⛔⛔ 接線：別的合約不可以進 Today ===")
    src = __import__("testkit").panel_source(HERE / "live_panel.py")
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    ob = fns["on_bidask"]
    seg = ast.get_source_segment(src, ob)
    i_push, i_gate, i_feed = seg.find("DEPTH.push(ba)"), seg.find("_is_main_code("), seg.find("feed_quote(")
    chk("  on_bidask：先錄（push）→ 再擋（_is_main_code）→ 才餵 Today", 0 <= i_push < i_gate < i_feed, True)
    chk("  on_bidask：擋下來就 return", "return" in seg[i_gate:i_feed], True)
    chk("  on_bidask：TICKS.bidask 也在擋之後", i_gate < seg.find("TICKS.bidask("), True)
    ot = ast.get_source_segment(src, fns["on_tick"])
    chk("  on_tick：先擋再 feed", 0 <= ot.find("_is_main_code(") < ot.find(".feed("), True)
    # 把 _is_main_code 抽出來真的跑
    ns = {"PRODUCT": "TMF"}
    exec(ast.get_source_segment(src, fns["_is_main_code"]), ns)
    im = ns["_is_main_code"]
    chk("  微台 ⇒ 是", im("TMFJ6"), True)
    chk("  大台 ⇒ 不是", im("TXFJ6"), False)
    chk("  選擇權 ⇒ 不是", im("TXO33900J6"), False)
    chk("  ⭐ 週選（週三 TX4）⇒ 不是", im("TX434500J6"), False)
    chk("  ⭐ 週選（週五 TXU）⇒ 不是", im("TXU34500V6"), False)
    chk("  小台 ⇒ 不是（2026-09-30 加錄）", im("MXFJ6"), False)
    chk("  代碼讀不到 ⇒ 當成是（跟以前一樣）", (im(None), im("")), (True, True))
    chk("  connect() 有呼叫 depth_subscribe", "depth_subscribe(api, contract)" in
        ast.get_source_segment(src, fns["connect"]), True)

    # ================================================================ ⑥
    print("\n=== ⑥ depth_subscribe 挑合約（假 api）===")
    import types

    class C:
        def __init__(self, code, **kw):
            self.code = code
            self.__dict__.update(kw)

    class Right:
        def __init__(self, s):
            self.s = s

        def __str__(self):
            return self.s

    futs = [C("TXFR1", delivery_month="202610"), C("TXFK6", delivery_month="202611"),
            C("TXFJ6", delivery_month="202610")]
    opts = []
    for exp in (dt.date(2026, 9, 29), dt.date(2026, 10, 21), dt.date(2026, 11, 18)):
        for k in range(30000, 40001, 100):
            for r in ("C", "P"):
                opts.append(C("TXO%d%s%s" % (k, r, exp.month), delivery_date=exp, strike_price=float(k),
                              option_right=Right(r)))
    subd = []

    class Quote:
        def subscribe(self, c, **kw):
            subd.append(c.code)

        def unsubscribe(self, c, **kw):
            subd.remove(c.code)

    mxfs = [C("MXFR1", delivery_month="202610"), C("MXFK6", delivery_month="202611"),
            C("MXFJ6", delivery_month="202610")]
    api = types.SimpleNamespace(
        Contracts=types.SimpleNamespace(Futures=types.SimpleNamespace(TXF=futs, MXF=mxfs),
                                        Options=types.SimpleNamespace(TXO=opts)),
        quote=Quote(), snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
    fake_sj = types.ModuleType("shioaji")
    fake_sj.constant = types.SimpleNamespace(QuoteType=types.SimpleNamespace(BidAsk="BA"),
                                             QuoteVersion=types.SimpleNamespace(v1="v1"))
    sys.modules.setdefault("shioaji", fake_sj)
    real_sj = sys.modules["shioaji"]
    sys.modules["shioaji"] = fake_sj
    # ⭐ 2026-11-27 查詢預算：正式預設 DEPTH_OPT_ON=False（選擇權不訂）；這裡測「打開時」挑得對，關掉的那條另測
    logs = []
    ns = {"date": dt.date, "datetime": dt.datetime, "DEPTH_OPT_STRIKES": 10, "DEPTH_OPT_ON": True,
          "DEPTH_WOPT_ON": True, "DEPTH_WOPT_STRIKES": 10, "WOPT_SEEN": set(),
          "print": lambda *a, **k: logs.append(" ".join(str(x) for x in a)),
          "DEPTH_SUBS": {"contracts": [], "codes": [], "wopt_codes": [], "paused_day": None, "err": None, "at": None}}
    # ⭐ 2026-11-12 整理第 5 批：訂閱／退訂搬到 panel_depth.py（原樣）⇒ 從那支抽出來跑
    dsrc = (HERE / "panel_depth.py").read_text(encoding="utf-8")
    dtree = ast.parse(dsrc)
    dfns = {n.name: n for n in ast.walk(dtree) if isinstance(n, ast.FunctionDef)}
    # 週選類別清單照正本抽（⛔ 不在測試裡另抄一份）
    for n in dtree.body:
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "WOPT_CATS" for t in n.targets):
            exec(ast.get_source_segment(dsrc, n), ns)
    for name in ("_ymd", "depth_wopt_pick", "depth_subscribe", "depth_pause", "_is_wopt_code", "depth_view"):
        exec(ast.get_source_segment(dsrc, dfns[name]), ns)
    ds = ns["depth_subscribe"]
    got = ds(api, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    codes = [c.code for c in got]
    chk("  第一個是同交割月的大台（不是 R1）", codes[0], "TXFJ6")
    chk("  第二個是同交割月的小台（不是 R1）", codes[1], "MXFJ6")
    op_ = [c for c in got if c.code.startswith("TXO")]
    chk("  20 個選擇權", len(op_), 20)
    chk("  到期日 > 今天（當天到期的不要）", {c.delivery_date for c in op_}, {dt.date(2026, 10, 21)})
    chk("  履約價是 34567 附近 10 個", sorted({c.strike_price for c in op_}),
        [float(k) for k in range(34100, 35001, 100)])
    chk("  真的有訂（大台＋小台＋20 個選擇權）", len(subd), 22)
    ns["DEPTH_SUBS"].update(paused_day=None, contracts=[], codes=[])
    subd.clear()
    api_nomxf = types.SimpleNamespace(
        Contracts=types.SimpleNamespace(Futures=types.SimpleNamespace(TXF=futs),
                                        Options=types.SimpleNamespace(TXO=opts)),
        quote=Quote(), snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
    chk("  ⛔ 小台找不到 ⇒ 只少錄它、大台與選擇權照訂", len(ds(api_nomxf, C("TMFJ6", delivery_month="202610"),
                                                     today=dt.date(2026, 9, 29))), 21)
    subd.clear()
    got = ds(api, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    ns["depth_pause"](api, "測試")
    chk("  流量太高 ⇒ 退訂全部研究用合約", subd, [])
    chk("  同一天不再訂", ds(api, C("TMFJ6", delivery_month="202610")), [])
    ns["DEPTH_SUBS"]["paused_day"] = None
    bad = types.SimpleNamespace(Contracts=None, quote=Quote())
    chk("  出錯不往外丟", ds(bad, C("TMFJ6"), today=dt.date(2026, 9, 29)), [])
    chk("  錯誤有記下來（畫面看得到）", bool(ns["DEPTH_SUBS"]["err"]), True)
    ns["DEPTH_SUBS"].update(paused_day=None, contracts=[], codes=[], err=None)
    ns["DEPTH_OPT_ON"] = False
    ns["DEPTH_WOPT_ON"] = False          # ⭐ 12-12：快照月選週選共用 ⇒ 「不問快照」要兩個都關
    subd.clear()
    snaps = []
    api_off = types.SimpleNamespace(
        Contracts=api.Contracts, quote=Quote(), snapshots=lambda cs: snaps.append(1) or [types.SimpleNamespace(close=34567.0)])
    got = ds(api_off, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    chk("  ⭐ 選擇權關著 ⇒ 只訂大台＋小台", [c.code for c in got], ["TXFJ6", "MXFJ6"])
    chk("  ⭐ 選擇權關著 ⇒ 不問快照", snaps, [])
    ns["DEPTH_WOPT_ON"] = True
    chk("  ⭐ 正式預設是開的（11-30 打開回來）", "DEPTH_OPT_ON = True" in (HERE / "panel_depth.py").read_text(encoding="utf-8"), True)
    ns["DEPTH_OPT_ON"] = True

    # ================================================================ ⑦
    print("\n=== ⑦ ⭐ 週選（2026-12-12）===")
    chk("  正本的週選類別：不含月選 TXO、不含 TEO／TFO／TGO、全是 TX 開頭",
        ("TXO" in ns["WOPT_CATS"], any(k in ns["WOPT_CATS"] for k in ("TEO", "TFO", "TGO")),
         all(k.startswith("TX") for k in ns["WOPT_CATS"])), (False, False, True))
    chk("  正本的週選類別有 log 證據的那 9 個", {"TX1", "TX2", "TX4", "TX5", "TXU", "TXV", "TXX", "TXY", "TXZ"}
        <= set(ns["WOPT_CATS"]), True)

    def wk(cat, exp, as_str=False, step=50, lo=33000, hi=36000):
        out = []
        for k in range(lo, hi + 1, step):
            for r in ("C", "P"):
                out.append(C("%s%d%s%s" % (cat, k, r, exp.day), strike_price=float(k), option_right=Right(r),
                             delivery_date=exp.strftime("%Y/%m/%d") if as_str else exp))
        return out
    # 今天 09-29（二）。週選：TX5 今天到期（不要）、TXU 10-02（五，最近）、TX1 10-07（三）；月選 10-21。
    # 誘餌：TEO（電子選擇權）10-01、CDO（個股選擇權）09-30 —— 到期比週選還近，⛔ 一個都不能挑到
    wopt_ns = types.SimpleNamespace(
        TXO=opts, TX5=wk("TX5", dt.date(2026, 9, 29)), TXU=wk("TXU", dt.date(2026, 10, 2), as_str=True),
        TX1=wk("TX1", dt.date(2026, 10, 7)), TEO=wk("TEO", dt.date(2026, 10, 1)), CDO=wk("CDO", dt.date(2026, 9, 30)))
    snaps = []
    sub_kw = []

    class Quote2(Quote):
        def subscribe(self, c, **kw):
            sub_kw.append(kw.get("quote_type"))
            subd.append(c.code)
    api_w = types.SimpleNamespace(
        Contracts=types.SimpleNamespace(Futures=types.SimpleNamespace(TXF=futs, MXF=mxfs), Options=wopt_ns),
        quote=Quote2(), snapshots=lambda cs: snaps.append(1) or [types.SimpleNamespace(close=34567.0)])
    ns["DEPTH_SUBS"].update(paused_day=None, contracts=[], codes=[], wopt_codes=[], err=None)
    subd.clear()
    logs.clear()
    got = ds(api_w, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    wcodes = ns["DEPTH_SUBS"]["wopt_codes"]
    wo = [c for c in got if c.code in set(wcodes)]
    chk("  週選 20 個", len(wo), 20)
    chk("  月選照舊 20 個（10-21 到期）", len([c for c in got if c.code.startswith("TXO")]), 20)
    chk("  週選挑最近到期（> 今天）：全是 TXU 10-02（字串日期也認得；今天到期的 TX5 不要）",
        {c.code[:3] for c in wo}, {"TXU"})
    chk("  ⛔ 沒挑到 TEO／個股選擇權（到期比較近也不要）", [c.code for c in got if c.code[:3] in ("TEO", "CDO")], [])
    chk("  週選履約價是 34567 附近 10 個", sorted({c.strike_price for c in wo}),
        [float(k) for k in range(34350, 34801, 50)])
    chk("  週選每個履約價買權＋賣權都有", sorted(str(c.option_right) for c in wo), ["C"] * 10 + ["P"] * 10)
    chk("  真的有訂（大台＋小台＋月選 20＋週選 20）", len(subd), 42)
    chk("  全部只訂 BidAsk", set(sub_kw), {"BA"})
    chk("  ⛔ 快照只問一次（月選週選共用，不多問）", len(snaps), 1)
    chk("  週選都在 DEPTH_SUBS contracts 裡（流量保護會一起退）",
        set(wcodes) <= {c.code for c in ns["DEPTH_SUBS"]["contracts"]}, True)
    chk("  log 有一行「週選 20 個」", any("週選 20 個" in x and "TXU" in x for x in logs), True)
    chk("  月選那行沒混進週選代碼", any("已訂" in x and "TXU" not in x for x in logs), True)
    # ⛔⛔ 每一個真的會訂的週選代碼，丟進 live_panel 的 _is_main_code 都要擋下來（不進 Today）
    chk("  ⛔⛔ 週選代碼 _is_main_code 全部擋下", [k for k in wcodes if im(k)], [])
    chk("  ⛔⛔ 這次訂的所有研究用代碼 _is_main_code 全部擋下", [k for k in subd if im(k)], [])
    # 畫面：週選分開算
    ns["DEPTH"] = types.SimpleNamespace(stats=lambda: {
        "by_code": {"TMFJ6": 5, "TXFJ6": 4, "MXFJ6": 3, "TXO34500J6": 7, wcodes[0]: 11, wcodes[1]: 2},
        "dropped": 0, "lost_io": 0, "written": 32, "day": "2026-09-29"})
    ns.update(PRODUCT="TMF", DEPTH_WD={"stale_s": None})
    v = ns["depth_view"]()
    chk("  畫面：選擇權 7 筆、週選 13 筆分開", ("選擇權 7／" in v["msg"], "週選 13 筆" in v["msg"]), (True, True))
    chk("  畫面：訂了 43 個合約（研究用 42＋微台）", "訂了 43 個合約" in v["msg"], True)
    # 流量保護：連週選一起退
    ns["depth_pause"](api_w, "測試")
    chk("  ⛔ 流量太高 ⇒ 週選也一起退訂（全部清空）", subd, [])
    chk("  退訂後 wopt_codes 也清空", ns["DEPTH_SUBS"]["wopt_codes"], [])
    ns["DEPTH_SUBS"]["paused_day"] = None
    # 一鍵關
    ns["DEPTH_WOPT_ON"] = False
    subd.clear()
    got = ds(api_w, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    chk("  DEPTH_WOPT_ON=False ⇒ 只少週選（22 個）", (len(got), ns["DEPTH_SUBS"]["wopt_codes"]), (22, []))
    ns["DEPTH_WOPT_ON"] = True
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[])
    # 月選關、週選開 ⇒ 只訂週選、快照照樣只一次
    ns["DEPTH_OPT_ON"] = False
    subd.clear()
    snaps.clear()
    got = ds(api_w, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    chk("  月選關、週選開 ⇒ 大台＋小台＋週選 20、快照 1 次",
        (len(got), len(ns["DEPTH_SUBS"]["wopt_codes"]), [c.code for c in got if c.code.startswith("TXO")], len(snaps)),
        (22, 20, [], 1))
    ns["DEPTH_OPT_ON"] = True
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[])

    # 週選類別讀壞（例外）⇒ 其他照訂、不記成整段失敗
    class BadOpts:
        TXO = opts

        def __getattr__(self, name):
            raise RuntimeError("合約表壞了 " + name)
    api_bad = types.SimpleNamespace(
        Contracts=types.SimpleNamespace(Futures=types.SimpleNamespace(TXF=futs, MXF=mxfs), Options=BadOpts()),
        quote=Quote(), snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
    subd.clear()
    logs.clear()
    got = ds(api_bad, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    chk("  ⛔ 週選讀壞 ⇒ 大台＋小台＋月選照訂 22 個、err 沒記", (len(subd), ns["DEPTH_SUBS"]["err"]), (22, None))
    chk("  ⛔ 週選讀壞 ⇒ 印一行警告", sum("週選沒訂到" in x for x in logs), 1)
    # 週選訂閱本身丟錯 ⇒ 只少週選
    class QuoteWBad(Quote):
        def subscribe(self, c, **kw):
            if c.code[:3] in ns["WOPT_CATS"]:
                raise RuntimeError("訂不到")
            subd.append(c.code)
    api_wb = types.SimpleNamespace(Contracts=api_w.Contracts, quote=QuoteWBad(),
                                   snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[], err=None)
    subd.clear()
    logs.clear()
    ds(api_wb, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    chk("  ⛔ 週選訂閱丟錯 ⇒ 其他 22 個照訂、err 沒記", (len(subd), ns["DEPTH_SUBS"]["err"]), (22, None))
    chk("  ⛔ 週選訂閱丟錯 ⇒ 印一行警告", sum("週選沒訂到" in x for x in logs), 1)
    # ⭐ QA 12-12：週選只有部分訂不到 ⇒ 只剔掉失敗的那幾個、訊息寫「19／20」、計數不多算
    ns["WOPT_SEEN"].clear()
    bad_one = []

    class QuoteW1(Quote):
        def subscribe(self, c, **kw):
            if c.code[:3] in ns["WOPT_CATS"] and not bad_one:
                bad_one.append(c.code)
                raise RuntimeError("這個訂不到")
            subd.append(c.code)
    api_w1 = types.SimpleNamespace(Contracts=api_w.Contracts, quote=QuoteW1(),
                                   snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[], err=None)
    subd.clear()
    logs.clear()
    got = ds(api_w1, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
    S = ns["DEPTH_SUBS"]
    chk("  週選部分失敗 ⇒ 真的訂了 41 個、err 沒記", (len(subd), S["err"]), (41, None))
    chk("  週選部分失敗 ⇒ wopt_codes 19 個、不含失敗那個", (len(S["wopt_codes"]), bad_one[0] in S["wopt_codes"]),
        (19, False))
    chk("  週選部分失敗 ⇒ contracts／codes／回傳都剔掉失敗那個（退訂清單不多算）",
        (len(S["contracts"]), bad_one[0] in S["codes"], bad_one[0] in {c.code for c in got}), (41, False, False))
    chk("  週選部分失敗 ⇒ 畫面計數用的 WOPT_SEEN 不含失敗那個", (len(ns["WOPT_SEEN"]), bad_one[0] in ns["WOPT_SEEN"]),
        (19, False))
    chk("  週選部分失敗 ⇒ log 寫「週選 19／20 個」", any("週選 19／20 個" in x for x in logs), True)
    chk("  週選部分失敗 ⇒ 沒有印「週選沒訂到」", any("週選沒訂到" in x for x in logs), False)
    ns["depth_pause"](api_w1, "測試")
    chk("  週選部分失敗後退訂 ⇒ 全部清空", subd, [])
    ns["DEPTH_SUBS"]["paused_day"] = None

    # ⭐ QA 12-12：⛔ 大台／小台／月選訂閱丟錯 ⇒ 照舊整段記成「訂閱失敗」（週選的隔離不可以吞掉它們的錯）
    for who, pick in (("大台", lambda k: k.startswith("TXF")), ("小台", lambda k: k.startswith("MXF")),
                      ("月選", lambda k: k.startswith("TXO"))):
        class QuoteX(Quote):
            def subscribe(self, c, _p=pick, **kw):
                if _p(c.code):
                    raise RuntimeError("訂不到 " + c.code)
                subd.append(c.code)
        api_x = types.SimpleNamespace(Contracts=api_w.Contracts, quote=QuoteX(),
                                      snapshots=lambda cs: [types.SimpleNamespace(close=34567.0)])
        ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[], err=None)
        subd.clear()
        ds(api_x, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))
        chk("  ⛔ %s訂閱丟錯 ⇒ 記成「訂閱失敗」（畫面看得到）" % who,
            str(ns["DEPTH_SUBS"]["err"] or "").startswith("訂閱失敗"), True)
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[], err=None)

    # 沒有任何週選類別（合約表裡就沒有）⇒ 照舊
    ns["DEPTH_SUBS"].update(contracts=[], codes=[], wopt_codes=[], err=None)
    subd.clear()
    chk("  合約表沒有週選 ⇒ 照舊 22 個", len(ds(api, C("TMFJ6", delivery_month="202610"), today=dt.date(2026, 9, 29))), 22)
    chk("  ⭐ 正式預設週選是開的", "DEPTH_WOPT_ON = True" in (HERE / "panel_depth.py").read_text(encoding="utf-8"), True)
    sys.modules["shioaji"] = real_sj
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n" + ("全部通過" if not FAIL else "❌ %d 項失敗" % FAIL))
sys.exit(1 if FAIL else 0)
