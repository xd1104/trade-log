# -*- coding: utf-8 -*-
"""
【模擬】夜盤量放大（nvol，2026-12-02）的探針。⛔ 全部假資料、暫存資料夾；⛔ 不連永豐、不碰真的 sim_lanes/。
在守的事：
  ① 量比只用今晚以前、「有齊」的晚上（今晚與之後的量放多大都不影響；不齊的晚上不進歷史）
  ② 前面不到 20 晚 ⇒ 不做（no_hist）
  ③ 量比 < 1.5 ⇒ 不做，原因寫出量比；剛好 1.5 ⇒ 做
  ④ ≥ 1.5 ⇒ 方向／進場照夜盤順勢那一列，框 ±1.5%×進場價：停利／停損／同一分鐘兩邊都碰算停損／04:58 平
  ⑤ 夜盤順勢不做 ⇒ 不做；夜盤順勢沒定論 ⇒ pending
  ⑥ 本機 csv 還沒有今晚開盤那段的量 ⇒ pending（⛔ 不是不做）；開盤那 5 根不齊 ⇒ 不做
  ⑦ night_fvols() 從 csv 算：標籤 (T, T+5] 五根量加總、夏冬令、不齊給 None、還沒到給缺、依 mtime 快取、唯讀
  ⑧ 清單：在 LANES／SHOWN／DERIVED／LANE_SESS（夜盤）、名字、成本、圖畫夜盤、規則文字沒有禁字、台積電快攻回到畫面
  ⑨ 背景 _step_derived 跑得出來、寫進 sim_lanes、跟 DERIVED_EVAL 同一支
"""
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8")
import sim_lanes as S  # noqa: E402

FAIL = 0


def say(cond, name, extra=""):
    global FAIL
    FAIL += not cond
    print(("  OK   " if cond else "  FAIL ") + name + (f"  {extra}" if extra else ""))


def chk(name, got, want):
    global FAIL
    ok = got == want
    FAIL += not ok
    print(("  OK   " if ok else "  FAIL ") + name + ("" if ok else f"  (得到 {got!r}，期待 {want!r})"))


TMP = Path(tempfile.mkdtemp(prefix="__tmp__nvol-test-"))
S.SIM_DIR = TMP / "sim_lanes"
S.MIN1_CSV = TMP / "tmf_1min.csv"
E = date(2026, 6, 10)                   # 週三，夏令 ⇒ 美股 21:30，開盤 5 分鐘＝標籤 21:31~21:35
T35 = 21 * 60 + 35


def night_bars(path):
    """path(分鐘) ⇒ 價；E 15:01 ~ E+1 05:00 的 1 分 K（結束時間標記，高低＝收盤±1）"""
    rows = []
    t = datetime(E.year, E.month, E.day, 15, 1)
    end = datetime(E.year, E.month, E.day, 5, 0) + timedelta(days=1)
    m = 15 * 60 + 1
    while t <= end:
        p = path(m)
        rows.append({"ts": t.strftime("%Y-%m-%d %H:%M:%S"), "High": p + 1, "Low": p - 1, "Close": p})
        t += timedelta(minutes=1)
        m += 1
    return pd.DataFrame(rows)


def night(decision, entry=46000.0):
    if decision == "不做":
        return {"lane": "night", "date": str(E), "decision": "不做", "why": "flat", "reason": "假的不做原因",
                "points": None, "entry": None}
    return {"lane": "night", "date": str(E), "decision": decision, "why": "trend", "reason": "21:35 比 21:30 漲",
            "entry": entry, "exit": entry, "exit_reason": "收盤", "points": 1.0, "c": entry, "ref": entry - 10,
            "c_label": "21:35", "ref_label": "21:30", "us_open": "21:30"}


def hist(n, v=100.0, last=None):
    """E 以前 n 個有齊的晚上（每晚量 v）＋今晚 last。"""
    f = {E - timedelta(days=k + 1): v for k in range(n)}
    if last is not None:
        f[E] = last
    return f


FLAT = night_bars(lambda m: 46000.0)
W = 46000.0 * 0.015                       # 690

print("=== ① 量比只用過去、只用有齊的晚上 ===")
fv = hist(20, 100.0, 300.0)
r = S.nvol_eval(E, night("做多"), FLAT, fv)
chk("  量比＝今晚 ÷ 前 20 晚平均 = 3.0", r.get("rvol"), 3.0)
leak = dict(fv)
for k in range(1, 30):                    # 今晚之後的晚上量超大
    leak[E + timedelta(days=k)] = 10 ** 9
chk("  ⛔ 之後晚上的量不影響今晚", S.nvol_eval(E, night("做多"), FLAT, leak).get("rvol"), 3.0)
old = dict(fv)
old[E - timedelta(days=40)] = 10 ** 9     # 第 21 晚以前的不算
chk("  只看最近 20 晚（更早的不算）", S.nvol_eval(E, night("做多"), FLAT, old).get("rvol"), 3.0)
holes = dict(fv)
for k in range(21, 26):
    holes[E - timedelta(days=k)] = 100.0
holes[E - timedelta(days=1)] = None       # 前一晚不齊 ⇒ 跳過、往前補一晚
chk("  不齊的晚上不進歷史（往前補）", S.nvol_eval(E, night("做多"), FLAT, holes).get("rvol"), 3.0)
mix = hist(20, 100.0, 300.0)
mix[E - timedelta(days=1)] = 300.0        # 平均 (19×100＋300)/20 = 110
chk("  平均是算術平均（19×100＋300）/20=110 ⇒ 2.73", S.nvol_eval(E, night("做多"), FLAT, mix).get("rvol"), 2.73)

print("\n=== ② 前面不到 20 晚 ⇒ 不做 ===")
r = S.nvol_eval(E, night("做多"), FLAT, hist(19, 100.0, 300.0))
chk("  19 晚 ⇒ 不做 no_hist", (r["decision"], r["why"]), ("不做", "no_hist"))
r = S.nvol_eval(E, night("做多"), FLAT, hist(20, 100.0, 300.0))
chk("  20 晚 ⇒ 做", r["decision"], "做多")

print("\n=== ③ 量比 < 1.5 ⇒ 不做 ===")
r = S.nvol_eval(E, night("做多"), FLAT, hist(20, 100.0, 120.0))
chk("  1.2 倍 ⇒ 不做 low_vol", (r["decision"], r["why"]), ("不做", "low_vol"))
say("1.20 倍" in r["reason"] and "1.5" in r["reason"], "  原因寫出量比與門檻", r["reason"])
chk("  不做也記量比與夜盤順勢那晚點數", (r.get("rvol"), r.get("night_points")), (1.2, 1.0))
r = S.nvol_eval(E, night("做空"), FLAT, hist(20, 100.0, 149.9))
chk("  1.499 倍 ⇒ 不做", r["decision"], "不做")
r = S.nvol_eval(E, night("做空"), FLAT, hist(20, 100.0, 150.0))
chk("  剛好 1.5 倍 ⇒ 做", r["decision"], "做空")

print("\n=== ④ ≥ 1.5 ⇒ 照夜盤順勢方向＋±1.5% 框 ===")
big = hist(20, 100.0, 200.0)
r = S.nvol_eval(E, night("做多"), FLAT, big)
chk("  平盤 ⇒ 04:58 收盤平、點數 −7", (r["lane"], r["decision"], r["entry"], r["exit_reason"], r["exit_label"], r["points"]),
    ("nvol", "做多", 46000.0, "收盤", "04:58", -7.0))
chk("  框寬 ＝ 進場價 × 1.5%", r["tpsl_points"], round(W, 1))
chk("  成本 ＝ 夜盤順勢同一把（5＋2）", r["cost"], S.NIGHT_FEE + S.NIGHT_SPREAD)
up = night_bars(lambda m: 46000.0 if m <= T35 + 30 else 46000.0 + W + 5)
r = S.nvol_eval(E, night("做多"), up, big)
chk("  做多碰停利 ⇒ +690−7", (r["exit_reason"], r["exit"], r["points"], r["exit_label"]), ("停利", 46690.0, 683.0, "22:06"))
r = S.nvol_eval(E, night("做空"), up, big)
chk("  做空碰停損 ⇒ −690−7", (r["decision"], r["exit_reason"], r["exit"], r["points"]), ("做空", "停損", 46690.0, -697.0))
dn = night_bars(lambda m: 46000.0 if m <= T35 + 30 else 46000.0 - W - 5)
r = S.nvol_eval(E, night("做空"), dn, big)
chk("  做空碰停利", (r["exit_reason"], r["points"]), ("停利", 683.0))


both_bars = FLAT.copy()
k = both_bars.index[both_bars["ts"] == (E + timedelta(days=1)).strftime("%Y-%m-%d") + " 01:00:00"][0]
both_bars.loc[k, "High"] = 46000.0 + W + 10
both_bars.loc[k, "Low"] = 46000.0 - W - 10
r = S.nvol_eval(E, night("做多"), both_bars, big)
chk("  同一分鐘兩邊都碰 ⇒ 停損", (r["exit_reason"], r["points"], r["exit_label"]), ("停損", -697.0, "01:00"))
inside = FLAT.copy()
inside.loc[k, "High"] = 46000.0 + 460        # 1% 會碰、1.5% 不會
r = S.nvol_eval(E, night("做多"), inside, big)
chk("  是 1.5% 不是 1%（+460 沒碰到）", r["exit_reason"], "收盤")
odd = night_bars(lambda m: 46000.0 if m != T35 else 46100.0)
r = S.nvol_eval(E, night("做多", entry=46000.0), odd, big)
say(r.get("pending"), "  進場價跟夜盤順勢那一列對不上 ⇒ pending（⛔ 不猜）", str(r))
r = S.nvol_eval(E, night("做多", entry=46100.0), odd, big)
chk("  進場價＝標籤 (T,T+5] 最後一根收盤（＝夜盤順勢的 c）", (r["entry"], r["c_label"]), (46100.0, "21:35"))

print("\n=== ⑤ 夜盤順勢不做 ⇒ 不做 ===")
r = S.nvol_eval(E, night("不做"), FLAT, big)
chk("  不做 night_none", (r["decision"], r["why"]), ("不做", "night_none"))
say("假的不做原因" in r["reason"], "  原因照抄夜盤順勢", r["reason"])
say(S.nvol_eval(E, None, FLAT, big).get("pending"), "  夜盤順勢沒定論 ⇒ pending")

print("\n=== ⑥ 當晚缺量 ⇒ pending；不齊 ⇒ 不做 ===")
r = S.nvol_eval(E, night("做多"), FLAT, hist(20, 100.0))
chk("  本機還沒有今晚 ⇒ pending no_vol", (r.get("pending"), r.get("why")), (True, "no_vol"))
r = S.nvol_eval(E, night("做多"), FLAT, hist(20, 100.0, None) | {E: None})
chk("  今晚開盤 5 根不齊 ⇒ 不做 few_first", (r["decision"], r["why"]), ("不做", "few_first"))


print("\n=== ⑦ night_fvols() 從本機 csv 算 ===")


def csv_night(d, vol_at=None, skip=(), until=None):
    """d 那晚 15:01 ~ 隔天 05:00，Volume＝10；vol_at {分鐘: 量}；skip 拿掉的標籤分鐘；until 截到哪個時刻。"""
    out = []
    t = datetime(d.year, d.month, d.day, 15, 1)
    end = datetime(d.year, d.month, d.day, 5, 0) + timedelta(days=1)
    while t <= end:
        mi = t.hour * 60 + t.minute
        if until is not None and t > until:
            break
        if not (t.date() == d and mi in skip):
            v = (vol_at or {}).get(mi, 10) if t.date() == d else 10
            out.append({"ts": t.strftime("%Y-%m-%d %H:%M:%S"), "Open": 1.0, "High": 1.0, "Low": 1.0,
                        "Close": 1.0, "Volume": v, "Amount": 0.0})
        t += timedelta(minutes=1)
    return out


Ds = date(2026, 6, 8)                         # 週一夏令 21:30
Dw = date(2026, 12, 1)                        # 週二冬令 22:30
Dh = date(2026, 6, 9)                         # 少一根
Dp = date(2026, 12, 2)                        # csv 只到 22:00（還沒到開盤那段）
rows = (csv_night(Ds, {21 * 60 + 30: 999, 21 * 60 + 31: 1, 21 * 60 + 32: 2, 21 * 60 + 33: 3, 21 * 60 + 34: 4,
                       21 * 60 + 35: 5, 21 * 60 + 36: 999})
        + csv_night(Dh, skip=(21 * 60 + 33,))
        + csv_night(Dw, {22 * 60 + 31: 7, 21 * 60 + 31: 999})
        + csv_night(Dp, until=datetime(2026, 12, 2, 22, 0)))
pd.DataFrame(rows).to_csv(S.MIN1_CSV, index=False)
h_csv = hashlib.sha256(S.MIN1_CSV.read_bytes()).hexdigest()
fv = S.night_fvols()
chk("  夏令：標籤 21:31~21:35 五根加總（不含 21:30、21:36）", fv.get(Ds), 15.0)
chk("  冬令：標籤 22:31~22:35", fv.get(Dw), 7.0 + 40.0)
chk("  少一根 ⇒ None（不齊）", (Dh in fv, fv.get(Dh)), (True, None))
chk("  csv 還沒到今晚開盤那段 ⇒ 沒有這晚（pending 用）", Dp in fv, False)
chk("  唯讀：csv 沒被動到", hashlib.sha256(S.MIN1_CSV.read_bytes()).hexdigest(), h_csv)
say(S.night_fvols() is fv, "  mtime 沒變 ⇒ 用快取")
pd.DataFrame(rows + csv_night(date(2026, 12, 3))).to_csv(S.MIN1_CSV, index=False)
fv2 = S.night_fvols()
say(fv2 is not fv and date(2026, 12, 3) in fv2 and fv2.get(Dp) is None, "  csv 換了 ⇒ 重算（前一晚後來補到 05:00 但開盤段缺 ⇒ None）",
    str(fv2.get(Dp)))

print("\n=== ⑧ 清單、名字、畫面 ===")
chk("  在 LANES、SHOWN、DERIVED", ("nvol" in S.LANES, "nvol" in S.SHOWN_LANES, "nvol" in S.DERIVED_LANES), (True, True, True))
chk("  名字／資料／盤別（寫死）", (S.LANE_NAME["nvol"], S.SRC_NAME["nvol"], S.LANE_SESS["nvol"]), ("夜盤量放大", "1 分 K", "夜盤"))
chk("  ⛔ 台積電快攻重新上畫面（2026-12-02）", ("tsm" in S.SHOWN_LANES, "tsm" in S.LANES, "tsm" in S.RETIRED_LANES),
    (True, True, False))
txt = S._rule_text("nvol") + json.dumps(S._rule_detail("nvol"), ensure_ascii=False)
for w in ("預測", "勝率", "建議"):
    chk(f"  規則文字沒有「{w}」", w in txt, False)
say(S._rule_text("nvol").endswith("⛔ 前瞻考試中，不會下單"), "  規則句結尾「⛔ 前瞻考試中，不會下單」")
say("1.5" in S._rule_text("nvol") and "20" in S._rule_text("nvol"), "  規則句講到 20 晚與 1.5")
for ln, want in (("nvol", "3,360"), ("tsm", "3,540")):
    dt = json.dumps(S._rule_detail(ln), ensure_ascii=False)
    say("下架" in dt and want in dt, "  %s 內頁有下架條件（回落 %s）" % (ln, want))
    say("下架" not in S._rule_text(ln), "  %s 卡片規則句不放下架條件" % ln)
S.SIM_DIR.mkdir(parents=True, exist_ok=True)
pd.DataFrame(rows).to_csv(S.MIN1_CSV, index=False)
chk("  （圖）不做那列寫得進去", S.append_row(S.nvol_eval(E, night("不做"), FLAT, big)), True)
ch = S.day_chart("nvol", str(E))
chk("  圖畫夜盤", ch["session"], "night")

print("\n=== ⑨ 背景 _step_derived 跑得出來、跟 DERIVED_EVAL 同一支 ===")
say(S.DERIVED_EVAL["nvol"](E, FLAT, {("night", str(E)): night("不做")})["why"] == "night_none",
    "  DERIVED_EVAL['nvol'] 讀 night 那一列")
say(S.DERIVED_EVAL["nvol"](E, FLAT, {}).get("pending"), "  night 沒定論 ⇒ pending")
# 背景 _step_derived：本機 csv 21 晚（前 20 晚開盤 5 分鐘每根量 10、最後一晚每根 40 ⇒ 4 倍），最後一晚夜盤順勢做多
shutil.rmtree(S.SIM_DIR, ignore_errors=True)
S.SIM_DIR.mkdir(parents=True)
nights, d = [], date(2026, 6, 26)              # 週五，往前湊 21 個平日晚上
while len(nights) < 21:
    if d.weekday() < 5:
        nights.append(d)
    d -= timedelta(days=1)
nights.reverse()
EL = nights[-1]
big5 = {21 * 60 + k: 40 for k in range(31, 36)}
allrows = []
for dd in nights:
    allrows += csv_night(dd, big5 if dd == EL else None)
df = pd.DataFrame(allrows).drop_duplicates("ts").sort_values("ts")
df.to_csv(S.MIN1_CSV, index=False)
nrow = dict(night("做多", entry=1.0), date=str(EL))
S.append_row(nrow)
rows0, _st = S.read_rows()
S._step_derived(datetime(EL.year, EL.month, EL.day, 6, 0) + timedelta(days=1), rows0)
got = S.read_rows()[0].get(("nvol", str(EL)))
chk("  背景跑出來、寫進 sim_lanes：做多、量比 4.0、從 night 來", (got or {}).get("decision"), "做多")
chk("  量比", (got or {}).get("rvol"), 4.0)
chk("  跟 DERIVED_EVAL 同一支算出來的一樣（去掉寫入時戳）",
    {k: v for k, v in (got or {}).items() if k != "wrote_at"},
    S.DERIVED_EVAL["nvol"](EL, df[pd.to_datetime(df["ts"]).dt.date.isin([EL, EL + timedelta(days=1)])], {("night", str(EL)): nrow}))

shutil.rmtree(TMP, ignore_errors=True)
print("\n%s（%d 項失敗）" % ("全部通過" if not FAIL else "有失敗", FAIL))
sys.exit(1 if FAIL else 0)
