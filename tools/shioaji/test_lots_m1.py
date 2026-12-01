# -*- coding: utf-8 -*-
"""
⭐ 2026-12-01 Benson 拍板：口數升級改 M1（tick-research/ladder_tradeoff_2026-12-01.md）。
   升級看 eq_up ＝ 過去 lots.UP_MIN_DAYS（20）個交易日（含今天）每天權益的最低值；
   出入金加回窗口（較早那幾天加上「它之後到今天」的淨出入金，goal.eff_deposit 那一套）。⛔ 減級完全不動。
這支守：
  ① eq_up 純函式：不滿 20 天用現有的；週末／休市列不算一天；窗口外的低點不算
  ② 11 月重播（真實 equity/ 數字）：權益幾天內衝過好幾級門檻 ⇒ M1 不會升到最高那級
  ③ 入金：窗口內入金 ⇒ eq_up 跟著加回（當天就升得上去，⛔ 不鎖 20 天）；券商漏寫、推得出來的入金也算
  ④ 出金：窗口內出金 ⇒ 較早那幾天扣回去（⛔ 不用出金前的高權益升級）
  ⑤ 減級沒變：照舊看當天權益（eq_up 低不會害它退級；當天權益跌破保護線照退）
  ⑥ live_check：盤中暴漲 ⛔ 不升、入金當場升、盤中出金扣回、週末隔開推不準時只往保守方向、沒給 rows 不跑
  ⑦ apply（面板接上券商現在那一列）跟 live_check 同一把尺；畫面那一條叫「權益（20 天最低）」、畫的是 eq_up
⛔ 寫檔全部導到暫存資料夾，不碰真的 LOTS_LEVEL.json。
用法：.venv/Scripts/python.exe -X utf8 tools/shioaji/test_lots_m1.py
"""
import json
import pathlib
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import lots  # noqa: E402

FAIL = 0


def chk(name, got, want):
    global FAIL
    ok = got == want
    FAIL += not ok
    print(("  OK   " if ok else "  FAIL ") + name + ("" if ok else "  (得到 %r，期待 %r)" % (got, want)))


REAL_LEVEL, REAL_LOG = lots.LEVEL_FILE, lots.LOG_DIR
TMP = pathlib.Path(tempfile.mkdtemp(prefix="__tmp__lots-m1-"))
lots.LEVEL_FILE = TMP / "LOTS_LEVEL.json"
lots.LOG_DIR = TMP / "lots"
lots.VOL_CSV = TMP / "__no_such.csv"
lots.warm_night = lambda *a, **k: None          # ⛔ 不在背景讀真的振幅
lots.KNOWN_CLOSED = set()

TP = dict(lots.TRIAL_DEFAULT, status="passed", passed_at="2026-10-21", jumped=True)
THR = {i + 1: r[0] for i, r in enumerate(lots._ladder())}


def fresh(**kw):
    shutil.rmtree(lots.LOG_DIR, ignore_errors=True)
    st = json.loads(json.dumps(lots.DEFAULT))
    st.update(kw)
    lots.LEVEL_FILE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")


def ctx_ok(**kw):
    c = {"retire": {"union": "ok", "trend": "ok"}, "retire_err": None,
         "quality": {"ok": True, "n": 30, "need": 30, "slip_avg": 3.2, "errors": []}, "incidents": []}
    c.update(kw)
    return c


def weekdays(start, n):
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(str(d))
        d += timedelta(days=1)
    return out


def flat(dates, eq):
    """⚠️ 不帶 settle_pl ⇒ goal.infer_deposit 推不出來 ⇒ 出入金只看 deposit 欄（不然權益一變就會被推成出入金）。"""
    return [{"date": d, "equity": float(eq), "deposit": 0.0} for d in dates]


def st():
    return lots.read_state()[0]


chk("UP_MIN_DAYS ＝ 20", lots.UP_MIN_DAYS, 20)
chk("階梯門檻（6／7／8／9 級）", (THR[6], THR[7], THR[8], THR[9]), (300000, 350000, 400000, 450000))

print("\n=== ① eq_up 純函式 ===")
chk("  沒有任何一列 ⇒ None", lots.eq_up([]), None)
R = flat(weekdays("2026-11-02", 3), 300000)
R[1]["equity"] = 280000.0
chk("  不滿 20 天 ⇒ 用現有的列（3 天最低 28 萬）", lots.eq_up(R), 280000.0)
D = weekdays("2026-10-01", 21)
R = flat(D, 500000)
R[0]["equity"] = 100000.0                         # 倒數第 21 個交易日 ⇒ 窗口外
chk("  21 個交易日前的低點 ⇒ 不算", lots.eq_up(R), 500000.0)
R[1]["equity"] = 200000.0                         # 倒數第 20 個交易日 ⇒ 窗口內
chk("  20 個交易日前（含今天）那天的低點 ⇒ 算", lots.eq_up(R), 200000.0)
# 週末列：夾在中間不算一天 ⇒ 窗口照樣是 20 個交易日（再往前那一天不會因為週末列被擠出去或拉進來）
R = flat(D, 500000)
R[1]["equity"] = 200000.0
W = R + [{"date": "2026-10-31", "equity": 500000.0}]   # 週六
W.sort(key=lambda r: r["date"])
R2 = flat(D[1:], 500000) + flat(weekdays("2026-10-30", 2)[1:], 500000)   # 往後多一個交易日 ⇒ D[1] 出窗口
R2[0]["equity"] = 200000.0
chk("  週末列不算一天（多一列週六，窗口還是含 D[1]）", lots.eq_up(W), 200000.0)
chk("  再多一個交易日 ⇒ D[1] 出窗口", lots.eq_up(R2), 500000.0)
chk("  休市平日不算一天（D[2] 標休市 ⇒ 窗口多往前一天、碰到 D[0]）",
    lots.eq_up(flat(D[:1], 100000) + flat(D[1:], 500000), closed={D[2]}), 100000.0)
chk("  週末列的權益照樣放進來比（只會更保守）",
    lots.eq_up(flat(D, 500000) + [{"date": "2026-11-01", "equity": 450000.0}]), 450000.0)

print("\n=== ② 11 月重播（equity/ 真實數字；11-02 已在 6＋3）===")
NOV = [("2026-10-21", 251561, 0), ("2026-10-22", 251561, 0), ("2026-10-27", 251561, 0),
       ("2026-10-28", 261597, 0), ("2026-10-29", 253947, 0), ("2026-10-30", 261189, 0),
       ("2026-11-02", 366541, 90000), ("2026-11-03", 366991, 0), ("2026-11-04", 366991, 0),
       ("2026-11-05", 338121, 0), ("2026-11-06", 522159, 0), ("2026-11-09", 542295, 0), ("2026-11-10", 601947, 0),
       ("2026-11-11", 603084, 0), ("2026-11-12", 626220, -3000), ("2026-11-13", 652366, 0)]
ROWS = [{"date": d, "equity": float(e), "deposit": float(dep)} for d, e, dep in NOV]
fresh(level=6, checked="2026-11-02", trial=TP, since="2026-11-02", up_at="2026-11-02")
lv_path = []
for i in range(7, len(ROWS)):                     # 11-03 起
    d = ROWS[i]["date"]
    r = lots.daily_check(ROWS[:i + 1], now=datetime.fromisoformat(d + "T14:05:00"), ctx=ctx_ok())
    lv_path.append((d, st()["level"]))
chk("  11-03～11-13 一級都沒升（M0 那時已經連跳到 13＋5）", sorted(set(x[1] for x in lv_path)), [6])
chk("  11-13 的 eq_up ＝ 33.51 萬（11-05 那天 338,121 扣掉 11-12 出金 3,000）", st()["conds"]["eq_up"], 335121.0)
chk("  11-13 當天權益 65.2 萬照樣記在 conds.eq（給進度條）", st()["conds"]["eq"], 652366.0)
c = [x for x in st()["conds"]["list"] if x["k"] == "eq"][0]
chk("  權益那一條：名字、數字、要的門檻（下一級 7＋3）", (c["name"], c["eq"], c["need"], c["ok"]),
    ("權益（20 天最低）", 335121.0, 350000, False))
chk("  沒有升級事件", [e for e in lots.read_log(50) if e.get("kind") in ("upgrade_confirmed", "upgrade_effective")], [])

print("\n=== ③ 入金：加回窗口，⛔ 不鎖 20 天 ===")
D = weekdays("2026-11-03", 20)
base = flat(D[:-1], 300000)
dep_row = {"date": D[-1], "equity": 360000.0, "deposit": 60000.0, "settle_pl": 0.0, "float_pl": 0.0, "fee": 0.0, "tax": 0.0}
chk("  券商有寫的入金 6 萬 ⇒ 前 19 天都加回 ⇒ eq_up 36 萬", lots.eq_up(base + [dep_row]), 360000.0)
fresh(level=6, checked=D[-2], trial=TP)
r = lots.daily_check(base + [dep_row], now=datetime.fromisoformat(D[-1] + "T14:05:00"), ctx=ctx_ok())
chk("  每日檢查：入金當天就升到 7＋3（自動）", (st()["level"], "upgrade_auto" in [e["kind"] for e in r["events"]]), (7, True))
gain = dict(dep_row, deposit=0.0, settle_pl=60000.0)
chk("  同樣多 6 萬但是賺來的 ⇒ eq_up 還是 30 萬", lots.eq_up(base + [gain]), 300000.0)
fresh(level=6, checked=D[-2], trial=TP)
lots.daily_check(base + [gain], now=datetime.fromisoformat(D[-1] + "T14:05:00"), ctx=ctx_ok())
chk("  ⛔ 賺來的不馬上升", st()["level"], 6)
# 券商漏寫（deposit 寫 0）但推得出來（相鄰兩天、已實現 0）⇒ eff_deposit 用推的
D2 = weekdays("2026-11-03", 3)                    # 二、三、四（相鄰）
leak = [dict(r, settle_pl=0.0, float_pl=0.0, fee=0.0, tax=0.0) for r in flat(D2, 300000)]
leak[-1]["equity"] = 360000.0
chk("  券商漏寫的入金（推得出來）也加回 ⇒ 36 萬", lots.eq_up(leak), 360000.0)
# 入金在窗口中間：入金那天之前的列加回、之後的列不重複加
mid = flat(D[:10], 300000) + [dict(dep_row, date=D[10])] + flat(D[11:], 360000)
chk("  入金在窗口中間（之前的列加回、之後的不重複加）⇒ 36 萬", lots.eq_up(mid), 360000.0)

print("\n=== ④ 出金：較早那幾天扣回去 ===")
wd = flat(D[:10], 400000) + [{"date": D[10], "equity": 450000.0, "deposit": -100000.0, "settle_pl": 150000.0}] \
    + flat(D[11:], 450000)
chk("  前 10 天 40 萬、第 11 天賺 15 萬又出金 10 萬 ⇒ eq_up 30 萬（⛔ 不是 40 萬）", lots.eq_up(wd), 300000.0)
fresh(level=6, checked=D[-2], trial=TP)
lots.daily_check(wd, now=datetime.fromisoformat(D[-1] + "T14:05:00"), ctx=ctx_ok())
chk("  ⛔ 不升到 9＋4（當天權益 45 萬）、也不升到 8＋3", st()["level"], 6)
chk("  出金前的低點已經出窗口 ⇒ 出金不影響", lots.eq_up(flat(weekdays("2026-10-01", 1), 100000)
                                                   + [{"date": "2026-10-02", "equity": 400000.0, "deposit": -50000.0}]
                                                   + flat(weekdays("2026-10-05", 20), 400000)), 400000.0)

print("\n=== ⑤ 減級沒變：照舊看當天權益 ===")
D = weekdays("2026-11-03", 20)
R = flat(D[:5], 310121) + flat(D[5:], 437562)     # 今天真實情況：在 8＋3、eq_up 31 萬、當天 43.8 萬
fresh(level=8, checked=D[-2], trial=TP, since="2026-11-17")
r = lots.daily_check(R, now=datetime.fromisoformat(D[-1] + "T14:05:00"), ctx=ctx_ok())
chk("  eq_up 31 萬（< 8＋3 保護線 34 萬）但當天 43.8 萬 ⇒ ⛔ 不退級", (st()["level"], [e["kind"] for e in r["events"]]),
    (8, []))
c = [x for x in st()["conds"]["list"] if x["k"] == "eq"][0]
chk("  升級那一條看 9＋4：eq_up 31 萬要 45 萬", (c["eq"], c["need"], c["ok"]), (310121.0, 450000, False))
R = flat(D[:-1], 600000) + flat(D[-1:], 330000)
fresh(level=8, checked=D[-2], trial=TP, since="2026-11-17")
r = lots.daily_check(R, now=datetime.fromisoformat(D[-1] + "T14:05:00"), ctx=ctx_ok())
chk("  當天 33 萬 < 保護線 34 萬 ⇒ 照退（退到 6＋3）", (st()["level"], "down_equity" in [e["kind"] for e in r["events"]]),
    (6, True))

print("\n=== ⑥ live_check（盤中）===")
D = weekdays("2026-11-03", 20)
past = flat(D[:-1], 300000)                       # 今天以前 19 個交易日都 30 万
TODAY = D[-1]
N = datetime.fromisoformat(TODAY + "T10:30:00")
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 0.0, "future_settle_profitloss": 160000.0})
chk("  盤中暴漲到 46 萬（賺來的）⇒ ⛔ 不升", (r["ran"], st()["level"]), (False, 6))
chk("  那時的 eq_up ＝ 30 萬", lots.eq_up_live(past, {"date": TODAY, "equity": 460000.0, "deposit": 0.0,
                                                    "settle_pl": 160000.0}), 300000.0)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0})
chk("  盤中入金 16 萬 ⇒ 當場升到 9＋4（45 萬那一級）", (st()["level"], "upgrade_auto" in [e["kind"] for e in r["events"]]),
    (9, True))
chk("  紀錄的 eq_up ＝ 46 萬", [e.get("eq_up") for e in lots.read_log(50) if e.get("kind") == "suggest"][:1], [460000.0])
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=None, live={"deposit_withdrawal": 160000.0})
chk("  ⛔ 沒給 rows ⇒ 不跑（不退回看當下權益）", (r["ran"], st()["level"]), (False, 6))
# 今天那一列已經落地（14:00 以後）⇒ 不用那一列、今天的出入金照券商現在那一份算（不重複加）
r = lots.eq_up_live(past + [{"date": TODAY, "equity": 460000.0, "deposit": 160000.0}],
                    {"date": TODAY, "equity": 460000.0, "deposit": 160000.0})
chk("  今天那一列已經在 rows 裡 ⇒ 入金不重複加（46 萬）", r, 460000.0)
# 窗口：今天以前 19 個交易日＋現在 ＝ 20 天（再往前那一天不算）
D21 = weekdays("2026-11-02", 21)
p20 = flat(D21[:1], 100000) + flat(D21[1:20], 300000)
chk("  盤中窗口 ＝ 今天以前 19 個交易日＋現在（第 20 個交易日前那天不算）",
    lots.eq_up_live(p20, {"date": D21[20], "equity": 300000.0}), 300000.0)
chk("  （往前多一天就算進來）",
    lots.eq_up_live(p20, {"date": D21[20], "equity": 300000.0}, n=21), 100000.0)
# 14:00 以後（今天那一列已落地；券商 15:00 起換成下一個交易日的已實現／出入金）
EV = flat(weekdays("2026-11-03", 19), 400000)                   # 到 11-27（五）
TUE_ROWS = EV + [{"date": "2026-11-30", "equity": 450000.0, "deposit": 0.0, "settle_pl": 50000.0}]
chk("  （今天那一列：日盤賺 5 萬 ⇒ 不是入金）", lots.eq_up(TUE_ROWS), 400000.0)
chk("  ⭐ 晚上 22:00 券商已換日（已實現 0、出入金 0）⇒ ⛔ 不把日盤賺的推成入金（eq_up 40 萬）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-11-30", "equity": 450000.0, "deposit": 0.0, "settle_pl": 0.0}), 400000.0)
chk("  晚上入金 10 萬 ⇒ 今晚先不算（只會晚升）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-11-30", "equity": 550000.0, "deposit": 100000.0, "settle_pl": 0.0}), 400000.0)
chk("  晚上出金 10 萬 ⇒ 當場扣（eq_up 30 萬）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-11-30", "equity": 350000.0, "deposit": -100000.0, "settle_pl": 0.0}), 300000.0)
chk("  過午夜（今天那一列變昨天）⇒ 晚上那筆入金算進去（eq_up 50 萬）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-12-01", "equity": 550000.0, "deposit": 100000.0, "settle_pl": 0.0}), 500000.0)
chk("  14:00 後的窗口跟每日檢查一樣是含今天那一列 20 個交易日",
    lots.eq_up_live(flat(D21[:1], 100000) + flat(D21[1:21], 300000), {"date": D21[20], "equity": 300000.0}), 300000.0)
# 盤中出金：較早的列扣回
p4 = flat(D[:-1], 400000)
chk("  盤中出金 5 萬（又賺 3 萬，現在 38 萬）⇒ eq_up 35 萬",
    lots.eq_up_live(p4, {"date": TODAY, "equity": 380000.0, "deposit": -50000.0, "settle_pl": 30000.0}), 350000.0)
# 週末隔開（上一列是週五、今天週一）⇒ infer_deposit 推不出來 ⇒ 只往保守方向
MON = "2026-11-30"
fri = flat(weekdays("2026-11-03", 19), 400000)    # 最後一列 11-27（五）
chk("  （上一列是週五）", fri[-1]["date"], "2026-11-27")
chk("  週一、券商沒寫出入金、賺 3 萬卻少了 2 萬（對不起來少 5 萬）⇒ 當出金扣（eq_up 35 萬，⛔ 不是 38 萬）",
    lots.eq_up_live(fri, {"date": MON, "equity": 380000.0, "deposit": 0.0, "settle_pl": 30000.0}), 350000.0)
chk("  （_live_dep 推出來的就是 −5 萬）",
    lots._live_dep(fri[-1], {"date": MON, "equity": 380000.0, "deposit": 0.0, "settle_pl": 30000.0}), -50000.0)
chk("  週一、對不起來多了 8 萬 ⇒ ⛔ 不當入金（eq_up 40 萬，等券商有寫）",
    lots.eq_up_live(fri, {"date": MON, "equity": 480000.0, "deposit": 0.0, "settle_pl": 0.0}), 400000.0)
chk("  週一、券商有寫入金 8 萬 ⇒ 照寫的加回（48 萬）",
    lots.eq_up_live(fri, {"date": MON, "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0}), 480000.0)
chk("  欄位不夠推（沒有已實現）⇒ 0，eq_up 仍不高於現在權益",
    lots.eq_up_live(fri, {"date": MON, "equity": 380000.0}), 380000.0)

print("\n=== ⑦ apply／畫面 ===")
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0})
lots.AUTO_UPGRADE = False
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0})
sug = st()["suggest"]
chk("  只出建議（手動那條退路）：建議 9＋4、存的 eq 是 eq_up", (sug["to"], sug["eq"]), (9, 460000.0))
live_last = {"date": TODAY, "equity": 460000.0, "deposit": 0.0, "settle_pl": 160000.0, "live": True}
ok, msg = lots.apply_upgrade(sug["id"], now=N, rows=past + [live_last], ctx=ctx_ok())
chk("  apply 帶「面板接上的現在那一列」：那一刻其實是賺來的 ⇒ 重驗不過、⛔ 不升", (ok, st()["level"]), (False, 6))
ok, msg = lots.apply_upgrade(sug["id"], now=N, rows=past + [dict(live_last, deposit=160000.0, settle_pl=0.0)],
                             ctx=ctx_ok())
chk("  同一份、券商有寫入金 ⇒ 升得上去", (ok, st()["level"]), (True, 9))
lots.AUTO_UPGRADE = True
# 畫面：現在權益已經過下一級，但 eq_up 還沒 ⇒ ⛔ 不寫「權益到了」
fresh(level=6, checked=D[-2], trial=TP)
lots.daily_check(past + flat([TODAY], 300000), now=datetime.fromisoformat(TODAY + "T14:05:00"), ctx=ctx_ok())
P = lots.panel(now=N, eq=460000.0, eq_up=320000.0)
c = [x for x in P["conds"] if x["k"] == "eq"][0]
chk("  權益那一條叫「權益（20 天最低）」、畫的是 eq_up 32 萬", (c["name"], c["ok"], "32 萬" in c["html"]),
    ("權益（20 天最低）", False, True))
chk("  ⛔ 結論不寫「權益到了」（下一級 7＋3 還差 3 萬）", P["verdict"]["title"], "離下一級還差 3 萬")
chk("  進度條照舊是現在的權益（46 萬）", P["bar"]["eq_txt"], "46 萬")
chk("  端出 eq_up 給其他卡用", P["eq_up"], 320000.0)
P2 = lots.panel(now=N, eq=460000.0)
chk("  沒給 eq_up ⇒ 用上次檢查存的（30 萬），⛔ 不退回現在的 46 萬", [x for x in P2["conds"] if x["k"] == "eq"][0]["ok"], False)
G = lots.goal_overlay({"ok": True, "eq": 460000.0, "steps": [{"lvl": 7, "eq": 350000}]}, P)
chk("  【帳戶】目標卡：⛔ 不寫「權益已經夠」、寫 20 天最低還差多少", ("已經夠" in G["pos"], "還差 30,000 元" in G["pos"],
                                                       G["steps"][0]["state"]), (False, True, ""))

chk("⛔ 沒碰到真的狀態檔路徑", (lots.LEVEL_FILE != REAL_LEVEL, lots.LOG_DIR != REAL_LOG), (True, True))
shutil.rmtree(TMP, ignore_errors=True)
print("\n總結：" + ("全部通過 ✅" if not FAIL else "⛔ 有 %d 項沒過" % FAIL))
sys.exit(1 if FAIL else 0)
