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
# ⭐ 2026-12-03：正式改回「過門檻就升」（UP_MIN_DAYS=1）；這支照舊驗 M1 的窗口算法（要回 M1 只改回 20）⇒ 這裡切到 20 天
PROD_UP_MIN_DAYS = lots.UP_MIN_DAYS
lots.UP_MIN_DAYS = 20
lots.EQ_UP_NAME = "權益（%d 天最低）" % lots.UP_MIN_DAYS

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


chk("正式設定 UP_MIN_DAYS ＝ 1（12-03 改回過門檻就升）", PROD_UP_MIN_DAYS, 1)
chk("這支測試切到 20 天驗 M1 窗口", lots.UP_MIN_DAYS, 20)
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
chk("  ⭐ 品管 r2：券商沒寫、推出來多了 6 萬 ⇒ ⛔ 不當入金（30 萬；寧可晚生效）", lots.eq_up(leak), 300000.0)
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
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0, "_at": TODAY + "T10:30:00"})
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
chk("  ⭐ 品管 r2：過午夜、手上還是 21:34 問的那一份 ⇒ 晚上那筆入金 ⛔ 不算（40 萬；已知限制）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-12-01", "equity": 550000.0, "deposit": 100000.0, "settle_pl": 0.0,
                               "at": "2026-11-30" + "T21:34:00"}), 400000.0)
chk("  隔天 08:50 問到、券商在那一天寫了入金 ⇒ 算（50 萬）",
    lots.eq_up_live(TUE_ROWS, {"date": "2026-12-01", "equity": 550000.0, "deposit": 100000.0, "settle_pl": 0.0,
                               "at": "2026-12-01" + "T08:50:00"}), 500000.0)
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
chk("  週一 08:50 問的、券商有寫入金 8 萬 ⇒ 照寫的加回（48 萬）",
    lots.eq_up_live(fri, {"date": MON, "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0, "at": MON + "T08:50:00"}), 480000.0)
chk("  ⭐ 品管 r2：同上但拿不到問的時間 ⇒ ⛔ 不信入金（40 萬）",
    lots.eq_up_live(fri, {"date": MON, "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0}), 400000.0)
chk("  欄位不夠推（沒有已實現）⇒ 0，eq_up 仍不高於現在權益",
    lots.eq_up_live(fri, {"date": MON, "equity": 380000.0}), 380000.0)

print("\n=== ⑦ apply／畫面 ===")
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0, "_at": TODAY + "T10:30:00"})
lots.AUTO_UPGRADE = False
fresh(level=6, checked=D[-2], trial=TP)
r = lots.live_check(460000.0, now=N, ctx=ctx_ok(), rows=past,
                    live={"deposit_withdrawal": 160000.0, "future_settle_profitloss": 0.0, "_at": TODAY + "T10:30:00"})
sug = st()["suggest"]
chk("  只出建議（手動那條退路）：建議 9＋4、存的 eq 是 eq_up", (sug["to"], sug["eq"]), (9, 460000.0))
live_last = {"date": TODAY, "equity": 460000.0, "deposit": 0.0, "settle_pl": 160000.0, "live": True}
ok, msg = lots.apply_upgrade(sug["id"], now=N, rows=past + [live_last], ctx=ctx_ok())
chk("  apply 帶「面板接上的現在那一列」：那一刻其實是賺來的 ⇒ 重驗不過、⛔ 不升", (ok, st()["level"]), (False, 6))
ok, msg = lots.apply_upgrade(sug["id"], now=N, rows=past + [dict(live_last, deposit=160000.0, settle_pl=0.0, at=TODAY + "T10:30:00")],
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

print("\n=== ⑧ 品管 r1 退件（12-01）===")


def full(dates, eq, first_settle=0.0):
    """帶已實現的列（跟 equity/ 一樣）：每一列的已實現＝跟前一列的權益差（⇒ 推不出出入金）。"""
    out, prev = [], None
    for d_ in dates:
        out.append({"date": d_, "equity": float(eq if not callable(eq) else eq(d_)), "deposit": 0.0,
                    "settle_pl": (first_settle if prev is None else float(eq if not callable(eq) else eq(d_)) - prev),
                    "float_pl": 0.0, "fee": 0.0, "tax": 0.0})
        prev = out[-1]["equity"]
    return out


# 必修 1：週末沒列（11-27 起週末不問券商）、週五 14:05 之後出金 20 萬、週一那列出入金欄 0
F19 = weekdays("2026-11-03", 19)                            # 到 11-27（五）
QA = full(F19, lambda d_: 450000.0 if d_ == F19[0] else 700000.0)
MONR = {"date": "2026-11-30", "equity": 500000.0, "deposit": 0.0, "settle_pl": 0.0, "float_pl": 0.0, "fee": 0.0, "tax": 0.0}
chk("  必修 1：週末沒列、週五晚出金 20 萬、週一出入金欄 0 ⇒ eq_up 25 萬（舊版 45 萬）", lots.eq_up(QA + [MONR]), 250000.0)
fresh(level=8, checked="2026-11-27", trial=TP, up_at="2026-10-01")
r = lots.daily_check(QA + [MONR], now=datetime(2026, 11, 30, 14, 6), ctx=ctx_ok())
chk("  必修 1：每日檢查 ⛔ 不升（舊版自動升到 9＋4）", (st()["level"], [e["kind"] for e in r["events"]]), (8, []))
chk("  必修 1：有週末列時一樣是 25 萬",
    lots.eq_up(QA + [dict(MONR, date="2026-11-28"), dict(MONR, date="2026-11-29"), MONR]), 250000.0)
chk("  必修 1：相隔超過一天、多了錢（券商沒寫）⇒ ⛔ 不當入金",
    lots.eq_up(full(F19, 400000.0) + [dict(MONR, equity=480000.0)]), 400000.0)
chk("  必修 1：相隔超過一天、券商有寫入金 ⇒ 照寫的加回",
    lots.eq_up(full(F19, 400000.0) + [dict(MONR, equity=480000.0, deposit=80000.0)]), 480000.0)
# 必修 2：14:05 落地後、晚上下一次問券商之前，手上那一份＝14:05 那一份 ⇒ 日盤淨賺 ⛔ 不可以當出金
D20 = weekdays("2026-11-03", 20)
DAYR = full(D20[:19], 300000.0) + [{"date": D20[19], "equity": 400000.0, "deposit": 0.0, "settle_pl": 100000.0,
                                    "float_pl": 0.0, "fee": 500.0, "tax": 300.0}]
DAYR[-1]["equity"] = 400000.0 - 800.0
snap = {"date": D20[19], "equity": 399200.0, "deposit": 0.0, "settle_pl": 100000.0, "fee": 500.0, "tax": 300.0}
chk("  必修 2：（每日檢查）日盤賺 10 萬 ⇒ 30 萬", lots.eq_up(DAYR), 300000.0)
chk("  必修 2：畫面 14:05～21:34（券商那份＝14:05 問的那份）⇒ 一樣 30 萬（舊版 20 萬）",
    lots.eq_up_live(DAYR, dict(snap, at=D20[19] + "T14:05:12")), 300000.0)
chk("  必修 2：14:30 問的（還不到 15:00）、之後又入金 5 萬 ⇒ 差額算入金",
    lots.eq_up_live(DAYR, dict(snap, equity=449200.0, deposit=50000.0, at=D20[19] + "T14:30:00")), 350000.0)
chk("  必修 2（r2）：券商那份是 14:05 問的（at）⇒ 日盤賺的不扣（30 萬）",
    lots.eq_up_live(DAYR, dict(snap, at=D20[19] + "T14:05:12")), 300000.0)
chk("  必修 2（r2）：拿不到時間 ⇒ 保守（兩種都算取少的；日盤賺的會先被扣，⛔ 不會多升）",
    lots.eq_up_live(DAYR, snap) <= 300000.0, True)
chk("  必修 2：已換成下一個交易日（已實現變了）⇒ 照舊只認出金",
    lots.eq_up_live(DAYR, dict(snap, equity=409200.0, settle_pl=10000.0, fee=0.0, tax=0.0, at=D20[19] + "T22:10:00")), 300000.0)
# 必修 2：關掉自動升級時，手動確認不可以被錯拒
lots.AUTO_UPGRADE = False
R2 = full(D20[:19], 300000.0) + [{"date": D20[19], "equity": 380000.0, "deposit": 60000.0, "settle_pl": 20000.0,
                                  "float_pl": 0.0, "fee": 0.0, "tax": 0.0}]
fresh(level=6, checked=D20[18], trial=TP)
lots.daily_check(R2, now=datetime.fromisoformat(D20[19] + "T14:05:00"), ctx=ctx_ok())
sug = st()["suggest"]
chk("  必修 2：入金 6 萬＋日盤賺 2 萬 ⇒ 建議 7＋3（eq_up 36 萬）", (sug.get("ok"), sug.get("to"), sug.get("eq")), (True, 7, 360000.0))
ok, msg = lots.apply_upgrade(sug["id"], now=datetime.fromisoformat(D20[19] + "T18:00:00"),
                             rows=R2 + [dict(R2[-1], live=True, at=D20[19] + "T14:05:00")], ctx=ctx_ok())
chk("  必修 2：18:00 手動確認（券商那份還是 14:05 那份）⇒ 升得上去（舊版錯拒）", (ok, st()["level"]), (True, 7))
# 建議 5：apply 沒帶 rows ⇒ 只信 M1 算的建議
fresh(level=6, checked=D20[19], trial=TP,
      suggest={"ok": True, "id": "%s:6>7" % D20[19], "kind": "jump", "from": 6, "to": 7, "lots": "7＋3",
               "eq": 360000.0, "eq_date": D20[19], "made": D20[19], "why": [], "conds": []})
ok, msg = lots.apply_upgrade("%s:6>7" % D20[19], now=datetime.fromisoformat(D20[19] + "T18:00:00"), ctx=ctx_ok())
chk("  建議 5：舊版建議（沒有 eq_kind）、沒帶 rows ⇒ ⛔ 不升", (ok, st()["level"]), (False, 6))
lots.AUTO_UPGRADE = True
# 建議 3：今天不是交易日 ⇒ 窗口取 20 列（現在不算一天）
W20 = weekdays("2026-11-02", 20)                            # 11-02（一）～ 11-27（五）
WR = full(W20, lambda d_: 100000.0 if d_ == W20[0] else 300000.0)
chk("  建議 3：週六（不是交易日）⇒ 往前 20 個交易日都算（含 11-02 的 10 萬）",
    lots.eq_up_live(WR, {"date": "2026-11-28", "equity": 300000.0, "deposit": 0.0, "settle_pl": 0.0}), 100000.0)
chk("  建議 3：週一（交易日）⇒ 往前 19 個＋現在（11-02 出窗口）",
    lots.eq_up_live(WR, {"date": "2026-11-30", "equity": 300000.0, "deposit": 0.0, "settle_pl": 0.0}), 300000.0)
# 建議 4：舊存檔（權益那一條存的是當下權益、沒有 conds.eq_up）、又問不到券商 ⇒ ⛔ 不掛「20 天最低」的名字畫當下權益
fresh(level=6, checked=D20[19], trial=TP,
      conds={"at": D20[19], "eq": 460000.0, "to": 7, "kind": "jump", "ok": False, "why": [],
             "list": [{"k": "eq", "name": "權益", "ok": True, "eq": 460000.0, "need": 350000, "gap": 0}]})
P = lots.panel(now=N, eq=None)
c = [x for x in P["conds"] if x["k"] == "eq"][0]
chk("  建議 4：舊存檔、沒給 eq_up ⇒ 不拿舊的當下權益（算不出來就照實講）", (P["eq_up"], c["ok"], "46" in c["html"]),
    (None, None, False))
fresh(level=6, checked=D20[19], trial=TP, conds={"at": D20[19], "eq": 460000.0, "eq_up": 330000.0, "to": 7, "list": []})
chk("  建議 4：新存檔 ⇒ 讀 conds.eq_up", lots.panel(now=N, eq=None)["eq_up"], 330000.0)

print("\n=== ⑨ 品管 r2 退件（12-01）：同一天只看問的時間；推不準只往保守 ===")
# 品管 m1_r2b：像真實 11-20（日盤沒交易、出金 −3,000），21:34 問券商、出入金欄已歸零（照交易日的話）
B20 = weekdays("2026-10-26", 20)                             # 10-26 ～ 11-20（五）
RB = full(B20, lambda d_: 451000.0 if d_ == B20[0] else 460000.0)
RB[-1].update(equity=457000.0, deposit=-3000.0, settle_pl=0.0)
chk("  r2b：每日檢查 eq_up ＝ 44.8 萬（最舊那天 45.1 萬扣出金 3,000）", lots.eq_up(RB), 448000.0)
for nm, dep in (("出入金欄歸零（照交易日）", 0.0), ("出入金欄沒歸零（照日曆）", -3000.0)):
    fresh(level=8, checked=B20[-1], trial=TP, up_at="2026-10-01")
    r = lots.live_check(457000.0, now=datetime(2026, 11, 20, 21, 34, 10), ctx=ctx_ok(), rows=RB,
                        live={"equity_amount": 457000.0, "deposit_withdrawal": dep, "future_settle_profitloss": 0.0,
                              "fee": 0.0, "tax": 0.0, "_at": B20[-1] + "T21:34:05"})
    chk("  r2b：21:34 問券商、%s ⇒ ⛔ 不升 9＋4（舊版當成入金 +3,000 ⇒ 45.1 萬 ⇒ 自動升）" % nm,
        (st()["level"], [e["kind"] for e in r["events"]]), (8, []))
    chk("  r2b：那時的 eq_up 還是 44.8 萬（%s）" % nm,
        lots.eq_up_live(RB, {"date": B20[-1], "equity": 457000.0, "deposit": dep, "settle_pl": 0.0, "at": B20[-1] + "T21:34:05"}),
        448000.0)
# 反向：今天入金 5 萬（今天那列有寫），21:34 出入金欄歸零 ⇒ ⛔ 不可以變成假出金（品管建議 1：晚上畫面數字錯）
RA = full(B20[:-1], 450000.0) + [{"date": B20[-1], "equity": 500000.0, "deposit": 50000.0, "settle_pl": 0.0,
                                  "float_pl": 0.0, "fee": 0.0, "tax": 0.0}]
chk("  反向：每日檢查 ＝ 50 萬", lots.eq_up(RA), 500000.0)
for nm, dep in (("歸零", 0.0), ("沒歸零", 50000.0)):
    chk("  反向：21:34 出入金欄%s ⇒ 一樣 50 萬（不把今天的入金當成晚上出金）" % nm,
        lots.eq_up_live(RA, {"date": B20[-1], "equity": 500000.0, "deposit": dep, "settle_pl": 0.0, "at": B20[-1] + "T21:34:05"}),
        500000.0)
chk("  反向：21:34 之後真的又出金 3 萬 ⇒ 當場扣（47 萬）",
    lots.eq_up_live(RA, {"date": B20[-1], "equity": 470000.0, "deposit": 0.0, "settle_pl": 0.0, "at": B20[-1] + "T21:34:05"}),
    470000.0)
chk("  反向：晚上（≥ 15:00）券商寫了入金 ⇒ ⛔ 不信（只會晚升）",
    lots.eq_up_live(RA, {"date": B20[-1], "equity": 560000.0, "deposit": 110000.0, "settle_pl": 0.0, "at": B20[-1] + "T21:34:05"}),
    500000.0)
# 晚上兩種假設都要算：照日曆的話已實現還是今天的（日盤賠 5 萬）⇒ 只用「換日」那個假設會把晚上出金 3 萬藏掉
RL = full(B20[:19], lambda d_: 300000.0 if d_ == B20[0] else 450000.0) + [
    {"date": B20[-1], "equity": 400000.0, "deposit": 0.0, "settle_pl": -50000.0, "float_pl": 0.0, "fee": 0.0, "tax": 0.0}]
chk("  日盤賠 5 萬的晚上又出金 3 萬（已實現還是今天的）⇒ 最舊那天 30 萬扣回 ⇒ 27 萬",
    lots.eq_up_live(RL, {"date": B20[-1], "equity": 370000.0, "deposit": 0.0, "settle_pl": -50000.0, "at": B20[-1] + "T21:34:05"}),
    270000.0)
chk("  （_live_dep：正的出入金欄沒有時間 ⇒ 0；負的照用）",
    (lots._live_dep(None, {"deposit": 5000.0}), lots._live_dep(None, {"deposit": -5000.0}),
     lots._live_dep(None, {"deposit": 5000.0, "date": "2026-12-01", "at": "2026-12-01T10:00:00"})), (0.0, -5000.0, 5000.0))

print("\n=== ⑩ PM 12-01：畫面顯示與升級判斷分開（晚上畫面＝每日檢查那個數，不跳）===")
# 11-06 那種大賺日：今天那列日盤賺 10 萬（DAYR：前 19 天 30 萬、今天 39.92 萬）
dv = lots.eq_up(DAYR)
for nm, sp in (("已實現還是今天的（照日曆）", 100000.0), ("已換成下一個交易日（已實現 0）", 0.0)):
    LV = dict(snap, settle_pl=sp, fee=(500.0 if sp else 0.0), tax=(300.0 if sp else 0.0), at=D20[19] + "T21:34:05", live=True)
    chk("  大賺日 21:34、%s ⇒ 畫面＝每日檢查（30 萬）" % nm, lots.eq_up_display(DAYR + [LV]), dv)
    chk("  （升級判斷照舊保守：%s）" % nm, lots.eq_up(DAYR + [LV]) <= dv, True)
LV = dict(snap, settle_pl=0.0, fee=0.0, tax=0.0, at=D20[19] + "T21:34:05", live=True)
chk("  晚上券商寫了出金 3 萬 ⇒ 畫面扣（27 萬）",
    lots.eq_up_display(DAYR + [dict(LV, equity=369200.0, deposit=-30000.0)]), dv - 30000.0)
chk("  晚上券商寫了入金 5 萬 ⇒ 畫面不加（等隔天）",
    lots.eq_up_display(DAYR + [dict(LV, equity=449200.0, deposit=50000.0)]), dv)
chk("  拿不到時間 ⇒ 一樣是每日檢查那個數", lots.eq_up_display(DAYR + [{k: v for k, v in LV.items() if k != "at"}]), dv)
# 像 11-20：今天那列已經記了出金 −3,000，晚上券商那一欄不管歸零還是還在 ⇒ 不重複扣
for dep in (0.0, -3000.0):
    LB = {"date": B20[-1], "equity": 457000.0, "deposit": dep, "settle_pl": 0.0, "at": B20[-1] + "T21:34:05", "live": True}
    chk("  今天那列已記出金、晚上那一欄 %s ⇒ 畫面＝每日檢查 44.8 萬（不重複扣）" % dep,
        lots.eq_up_display(RB + [LB]), 448000.0)
# 15:00 前 ⇒ 跟升級判斷同一個即時算法
L14 = dict(snap, equity=449200.0, deposit=50000.0, at=D20[19] + "T14:30:00", live=True)
chk("  14:30 問的 ⇒ 即時算法（同一天入金 5 萬加回 ⇒ 35 萬）", lots.eq_up_display(DAYR + [L14]), 350000.0)
chk("  沒有券商那一列 ⇒ 每日檢查那個數", lots.eq_up_display(DAYR), dv)

print("\n=== ⑪ 品管 r3：查詢時間要連日期；別天問的那一份一律當拿不到時間 ===")
# m1_r3b：週一 14:05 問到、當天入金 10 萬已寫進週一那列；之後都沒再問到券商
R3 = weekdays("2026-10-27", 20)                              # 到 11-23（一）
RR = [{"date": x, "equity": 340000.0, "deposit": 0.0, "settle_pl": 0.0, "float_pl": 0.0, "fee": 0.0, "tax": 0.0}
      for x in R3[:-1]]
RR.append({"date": R3[-1], "equity": 490000.0, "deposit": 100000.0, "settle_pl": 50000.0, "float_pl": 0.0, "fee": 0.0,
           "tax": 0.0})
chk("  r3b：（週一每日檢查 eq_up ＝ 44 萬）", lots.eq_up(RR), 440000.0)
STALE = {"equity_amount": 490000.0, "deposit_withdrawal": 100000.0, "future_settle_profitloss": 50000.0,
         "fee": 0.0, "tax": 0.0, "_at": "2026-11-23T14:05:10"}
for when in (datetime(2026, 11, 23, 23, 0), datetime(2026, 11, 24, 1, 0), datetime(2026, 11, 24, 8, 0)):
    fresh(level=8, checked=R3[-1], trial=TP, up_at="2026-10-01")
    r = lots.live_check(490000.0, now=when, ctx=ctx_ok(), rows=RR, live=STALE)
    chk("  r3b：%s 手上還是週一 14:05 那份 ⇒ ⛔ 不升（舊版入金加兩次 ⇒ 49 萬 ⇒ 升 9＋4）" % when,
        (st()["level"], [e["kind"] for e in r["events"]]), (8, []))
    lr = {"date": str(when.date()), "equity": 490000.0, "deposit": 100000.0, "settle_pl": 50000.0,
          "at": "2026-11-23T14:05:10"}
    chk("  r3b：%s 那時的 eq_up ≤ 44 萬" % when, lots.eq_up_live(RR, lr) <= 440000.0, True)
    chk("  r3b：%s 畫面＝每日檢查 44 萬（別天的那一份 ⇒ 不走即時算法）" % when, lots.eq_up_display(RR + [dict(lr, live=True)]), 440000.0)
chk("  （同一天 14:05 那份 ⇒ 還是當成今天、44 萬）",
    lots.eq_up_live(RR, {"date": R3[-1], "equity": 490000.0, "deposit": 100000.0, "settle_pl": 50000.0,
                         "at": "2026-11-23T14:05:10"}), 440000.0)
# 跨週末：週五 10:00 問的那一份（寫了入金 8 萬）到週一 08:00 還拿著 ⇒ 不信入金
FR = full(weekdays("2026-10-31", 19), 400000.0)              # 到 11-27（五）
chk("  （上一列是 11-26（四））", FR[-1]["date"], "2026-11-26")
chk("  跨週末：週五 10:00 那份在週一 08:00 ⇒ ⛔ 不信它的入金（40 萬）",
    lots.eq_up_live(FR, {"date": "2026-11-30", "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0,
                         "at": "2026-11-27T10:00:00"}), 400000.0)
chk("  同一份在週五當天 ⇒ 信（48 萬）",
    lots.eq_up_live(FR, {"date": "2026-11-27", "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0,
                         "at": "2026-11-27T10:00:00"}), 480000.0)
chk("  只有幾點（舊格式）⇒ 當拿不到時間（40 萬）",
    lots.eq_up_live(FR, {"date": "2026-11-27", "equity": 480000.0, "deposit": 80000.0, "settle_pl": 0.0,
                         "at": "10:00:00"}), 400000.0)
chk("  _fresh_day：今天 14:59 ／今天 15:00 ／昨天 10:00 ／只有幾點",
    [lots._fresh_day({"date": "2026-12-01", "at": a}) for a in
     ("2026-12-01T14:59:59", "2026-12-01T15:00:00", "2026-11-30T10:00:00", "10:00:00")], [True, False, False, False])
_src = (HERE / "live_panel.py").read_text(encoding="utf-8")
chk("  live_panel 帶給 lots 的是完整日期時間（at_full），⛔ 不是只有幾點",
    ('_at=EQUITY.get("at_full")' in _src, 'lr["at"] = str(EQUITY["at_full"])' in _src,
     '"at_full": now.isoformat(timespec="seconds")' in _src, '_at=EQUITY.get("at"))' in _src), (True, True, True, False))

chk("⛔ 沒碰到真的狀態檔路徑", (lots.LEVEL_FILE != REAL_LEVEL, lots.LOG_DIR != REAL_LOG), (True, True))
shutil.rmtree(TMP, ignore_errors=True)
print("\n總結：" + ("全部通過 ✅" if not FAIL else "⛔ 有 %d 項沒過" % FAIL))
sys.exit(1 if FAIL else 0)
