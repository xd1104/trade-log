# -*- coding: utf-8 -*-
"""
【夜盤自動下單】台積電快攻 —— **會真的送單的那一段**（2026-09-22 加，⛔ 預設關閉）。

規則（跟【模擬】「台積電快攻」同一條，研究 tick-research/scripts/night_controls.py）：
  美股開盤第一根 5 分 K（美東 9:30 開始、9:35 收完）台積電 ADR 走幅 ≥ 過去 40 晚的 8 成
  ⇒ 順著它的方向做台指 1 口；停利停損同寬 ＝ 進場價 × 過去 20 晚「進場到 04:58」振幅平均；
  沒碰到就 04:58 平。
  ⚠️ 即時只拿得到 **IEX**（免費方案），所以快不快用 IEX 的走幅跟 IEX 的歷史比
     （研究驗過：IEX 版回測每筆 +53、SIP 版 +46，沒有變差）。

⭐⭐ 2026-09-23 加第二條「夜盤跟勢」（`R`，Benson 知情後裁示可以上真單；⛔ 仍未通過前瞻驗證）：
  美股開盤後 10 分鐘（夏令 21:40／冬令 22:40）那一刻，台指現價 − 30 分鐘前那一分鐘的收盤
  ≥ 過去 40 晚同一個量的第 80 百分位（`trend_rule`，歷史讀【模擬】寫的 `trend_ctx.json`）⇒ 順勢 1 口。
  ⛔ **不設停利**（券商端一張單都沒有）；⭐ **保護停損 R_SL_PCT（11-23 起 3%）**（Benson 2026-09-23 拍板 ——
  研究是兩年只觸發 1 次、每月少賺約 2 點；【模擬】那條照研究不設停損，兩邊這一點**刻意不同**）。
  其餘抱到 04:58 平（跟台積電快攻同一段收盤平倉）。
  ⛔ T 與 R 同一時間只能開一條（開關檔只寫一個字母）—— 兩條同時出手方向一致 95%、損益相關 0.88。

⛔⛔ 開關：`NIGHT_ORDERS_ON`（內容寫 `T` 或 `R`）。**跟日盤的 `AUTO_ORDERS_ON` 完全分開**，動這個不會碰到日盤。
   ⛔ 這個模組**沒有任何一行會建立**那個檔（只做 exists／read／replace）—— 只有他自己建得出來。
   就算開了，真的送不送照樣受 `REAL_ORDERS_ON` 管（broker._send → is_live；沒有就只演練）。
⛔ 送單與平倉都在**自己的執行緒**上；4Hz 主迴圈（＝他的停損）一行都沒被改。
   價格用面板注入的 `quote_fn`（讀 Today.price／last_recv，就是停損看的那一個價）。
⛔ 停損：`broker.enter(..., sl_points=w)` ⇒ 面板停損迴圈照這一口自己的點數；停利是券商端限價單。
   ⚠️ 永豐沒有停損單 ⇒ **面板要整晚開著**，這件事畫面上一定要講。
"""
import json
import math
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np

import broker
import limit_room        # ⭐ 11-23 漲跌停空間保護（Benson 點頭）
import lots              # ⛔ 口數的唯一正本（2026-10-14 多口）：今晚送幾口（含夜盤波動規則 B）、風控上限
import risk_cap          # ⛔ 唯讀：本月自動單虧到上限就不送（2026-09-24 風控規則 B）
import trend_rule
import tsm_rule
import us_feed
from auto_fire import _decode_flag          # ⛔ BOM／UTF-16 的解法共用同一支（不寫第二份）

HERE = Path(__file__).resolve().parent
ARM_FLAG = HERE / "NIGHT_ORDERS_ON"      # ⛔ gitignore（NIGHT_ORDERS_ON*）；⛔ 這個模組不准建它
NF_DIR = HERE / "nightfire"              # ⛔ gitignore（含進場價與時間）
TSM_CTX = HERE / "tsm_ctx.json"          # 【模擬】那條每天早上更新的「過去每晚振幅」（唯讀）
TREND_CTX = HERE / "trend_ctx.json"      # 【模擬】「夜盤跟勢」每天早上更新的過去每晚走幅（唯讀）
ARM_MAX_BYTES = 64
# ⛔ 代號跟日盤的 A／U 分開命名空間；⛔ 不准用 C／D（【自動下單（模擬）】的代號）。
# ⛔ METHOD_NAME 只准新增、不准改值（改值會讓舊紀錄當場跟著改名）。
METHODS = ("T", "R")
METHOD_NAME = {"T": "台積電快攻", "R": "夜盤跟勢"}
SYM, FEED = "TSM", "iex"

# ── 夜盤跟勢（R）──
R_WAIT_S = 1            # 美股開盤 +10 分鐘那一刻之後等幾秒再看（訊號用前一分鐘收盤，等它收完）
R_SL_PCT = 0.03         # ⭐ 保護停損＝成交價的 3%（Benson 2026-09-23 定 2%；2026-11-23 回測後放寬到 3%）；⛔ 不設停利
R_SL_SAFE = 0.975       # 成交前先帶的保守停損 ＝ 報價 × R_SL_PCT × 這個數（滑價 2.5% 以內都不會超過上限）
R_CTX_MAX_AGE_TD = 7    # 走幅歷史最新那一晚離今晚超過幾個**交易日** ⇒ 歷史太舊（面板很久沒開）⇒ 不做
#    ⭐ 2026-11-05（Benson 同意健檢建議）：原本用日曆 10 天 ⇒ 過年長假後第一晚真單不做、模擬照做。
#       改跟 lots 同一把尺（lots.trading_gap：平日、而且不在休市表）。

ENTRY_WAIT_S = 3        # 第一根收完（done_at）之後等幾秒再問 Alpaca（K 棒要一點時間才出來）
FETCH_UNTIL_S = 90      # 問到 done_at + 90 秒還拿不到 ⇒ 今晚不做（⛔ 不猜）
LATE_S = 120            # 面板比 done_at 晚 2 分鐘以上才走到這一步（剛開機／看門狗）⇒ 不補單
QUOTE_MAX_AGE = 5       # 台指報價超過 5 秒沒更新就不送
QUOTE_WAIT_S = 20.0                       # ⭐ 2026-11-12：判斷那一刻報價不新鮮 ⇒ 最多再等這麼久（每 0.5 秒看一次），還是不新鮮才記 no_quote
WIDTH_MIN, WIDTH_MAX = 0.001, 0.03      # 框寬占進場價的合理範圍；超出 ⇒ 資料一定有問題 ⇒ 不送
import market_clock as MC   # noqa: E402  ⭐ 11-12 整理第 2 批：時刻正本
EOD_FROM = MC.NIGHT_EOD   # 04:58:00 起平倉
# ⭐ 2026-11-12 Benson 定「還是提早」：今晚那一筆 ≥ 5 口（微台等值，13＋5 起）⇒ 04:50:00 起平（CLAUDE.md 09-26 那條、
#    tick-research/night_exit_mxf_results_2026-11-12.md：我建議維持 04:58，他知情選提早）。4 口以下照舊 04:58。
EOD_EARLY_FROM = MC.NIGHT_EOD_EARLY
EOD_EARLY_QTY = MC.NIGHT_EOD_EARLY_QTY
EOD_UNTIL = MC.NIGHT_EOD_UNTIL
EOD_LATE_UNTIL = dtime(8, 45)   # 05:00 到這一刻之間補看 04:58 有沒有漏掉
EOD_RETRY_S = 5.0
EOD_PX_TOL = 3.0        # 認「是不是我們那一口」：方向一樣、進場價差 ≤ 3 點
POLL_S = 0.5
_MONTH_RE = re.compile(r"^\d{4}-\d{2}\.jsonl$")

WHY = {"off": "夜盤自動下單是關著的（沒有 NIGHT_ORDERS_ON）",
       "near_limit": "離漲跌停太近（剩下的空間比停損還小）",
       "bad": "開關檔看不懂", "late": "面板太晚才走到這一步（剛開機或剛重啟），今晚不補單",
       "no_us": "拿不到台積電 ADR 開盤那根 5 分 K（美股休市、Alpaca 沒回、或還沒出來）",
       "no_hist": "過去的歷史不夠", "not_fast": "不夠快", "no_quote": "台指報價不新鮮或不是夜盤時段",
       "bad_width": "停利停損框寬不合理（資料有問題）", "cannot": "現在不能進場",
       "send_fail": "送單失敗", "unsure": "上一次送到一半就中斷，不確定結果 —— 今晚不再送",
       "no_ref": "拿不到 30 分鐘前那一分鐘的台指價（面板那時沒收到報價）",
       "risk_cap": "本月自動單到了風控上限，這個月不送",
       "lots_zero": "夜盤跟勢現在的口數是 0（退休標準：退休）—— 今晚不送"}

_CFG = {"quote_fn": None, "session_fn": None, "minute_close_fn": None}
_ST = {"started": False, "errors": 0, "last_err": None, "last_err_at": None, "eod_try_at": 0.0,
       "hist_cache": {"E": None, "mvs": None}}
_MEM = {"E": None, "entry": None}         # 今晚那一口（recover_meta 只讀這裡）
_LOCK = threading.Lock()                  # ⛔ 只保護帳本寫檔（HTTP 執行緒會同時讀）


# ── 開關 ─────────────────────────────────────────────────────────────

def arm():
    """⇒ {"on", "method", "msg"}。⛔ 讀不懂就是關著（不猜一個做法）。"""
    try:
        if not ARM_FLAG.exists():
            return {"on": False, "method": None, "msg": WHY["off"]}
        txt = _decode_flag(ARM_FLAG.read_bytes()[:ARM_MAX_BYTES]).strip().upper()
    except Exception as e:
        return {"on": False, "method": None, "msg": WHY["bad"] + "：" + str(e)[:80]}
    if txt in METHODS:
        return {"on": True, "method": txt, "msg": "開著：%s" % METHOD_NAME[txt]}
    return {"on": False, "method": None,
            "msg": WHY["bad"] + "：讀到「%s」，要寫 %s" % (
                txt[:12], " 或 ".join("%s（%s）" % (k, METHOD_NAME[k]) for k in METHODS))}


def disarm():
    """⭐ 只會關、永遠不會開：把開關檔**改名**（內容留著，檔名就是幾點關的）。"""
    if not ARM_FLAG.exists():
        return True, "本來就是關著的"
    dest = ARM_FLAG.with_name(ARM_FLAG.name + ".off-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    try:
        ARM_FLAG.replace(dest)
    except Exception as e:
        return False, "關不掉：" + str(e)[:80]
    return True, "已經關掉夜盤自動下單（開關檔改名成 %s）" % dest.name


# ── 時刻 ─────────────────────────────────────────────────────────────

def evening_of(now):
    """現在屬於哪一晚的夜盤（15:00 以後＝今天；05:00 以前＝昨天）。不是平日晚上 ⇒ None。"""
    E = now.date() if now.hour >= 15 else (now.date() - timedelta(days=1) if now.hour < 5 else None)
    return E if (E is not None and E.weekday() < 5) else None


def done_at(E):
    """E 那晚美股開盤第一根 5 分 K 收完的台北時刻（夏令 21:35、冬令 22:35）。"""
    ny = datetime(E.year, E.month, E.day, 9, 35, tzinfo=us_feed.NY)
    return ny.astimezone(us_feed.TPE).replace(tzinfo=None)


def trend_at(E):
    """E 那晚「夜盤跟勢」看的那一刻：美股開盤 +10 分鐘的台北時刻（夏令 21:40、冬令 22:40）。"""
    ny = datetime(E.year, E.month, E.day, 9, 30, tzinfo=us_feed.NY) + timedelta(
        minutes=trend_rule.ENTRY_OFFSET)
    return ny.astimezone(us_feed.TPE).replace(tzinfo=None)


def decide_at(E, method):
    """那一條做法今晚幾點開始判斷（⛔ 關著時照台積電快攻的時刻記「關著」那一列）。"""
    if method == "R":
        return trend_at(E) + timedelta(seconds=R_WAIT_S)
    return done_at(E) + timedelta(seconds=ENTRY_WAIT_S)


def look_at(E, method):
    """畫面上「今晚幾點看」。"""
    return (trend_at(E) if method == "R" else done_at(E)).strftime("%H:%M")


def _mem_evening(now):
    """
    部位認人用的「是哪一晚」：夜盤中 ＝ evening_of(now)；
    ⭐ 2026-11-05（Benson 同意健檢建議）05:00～15:00 ＝ 昨晚（04:58 沒平掉的那一口白天重啟也要認得，
       ⛔ 不然停損會掉回手動 130 點）。週末／不是平日晚上 ⇒ None。
    """
    E = evening_of(now)
    if E is None and 5 <= now.hour < 15:
        E = evening_of(now.replace(hour=4, minute=59))
    return E


_EOD_SETTLED = ("closed", "flat", "done_elsewhere", "not_ours")   # 04:58 已經有定論 ⇒ 白天不再認那一口


def eod_from(qty):
    """這一筆（微台等值口數）幾點開始收盤平倉 ⇒ (時, 分, 秒)。看不懂的口數 ⇒ 照舊 04:58。"""
    if isinstance(qty, int) and not isinstance(qty, bool) and qty >= EOD_EARLY_QTY:
        return EOD_EARLY_FROM
    return EOD_FROM


def eod_hm(qty):
    """畫面／推播用的「幾點平」字串（HH:MM）。"""
    h, m, _s = eod_from(qty)
    return "%02d:%02d" % (h, m)


def _ent_qty(ent):
    """帳本那一筆的口數（成交口數沒定案 ⇒ 取送出去的跟成交的大的那個；舊帳本沒有 ⇒ 1）。"""
    q = ent.get("qty") if isinstance(ent.get("qty"), int) and not isinstance(ent.get("qty"), bool) else 1
    if ent.get("fill_unsure") and isinstance(ent.get("qty_sent"), int) and not isinstance(ent.get("qty_sent"), bool):
        q = max(q, ent["qty_sent"])
    return q


def _in(now, a, b):
    t = (now.hour, now.minute, now.second)
    return a <= t < b


# ── 帳本（nightfire/YYYY-MM.jsonl；E 那晚的列都記在 E 的月份）─────────

def _path(E):
    return NF_DIR / ("%s.jsonl" % str(E)[:7])


def _append(row):
    with _LOCK:
        NF_DIR.mkdir(parents=True, exist_ok=True)
        out = dict(row, at=datetime.now().isoformat(timespec="seconds"))
        with _path(date.fromisoformat(row["E"])).open("a", encoding="utf-8") as f:
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
            f.flush()
    return out


def rows_of(E):
    p = _path(E)
    out = []
    try:
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                o = json.loads(ln)
            except Exception:
                continue
            if isinstance(o, dict) and o.get("E") == str(E):
                out.append(o)
    except OSError:
        pass
    return out


def _entry_of(rows):
    """今晚真的開出去的那一口（result ok）；沒有 ⇒ None。"""
    for o in rows:
        if o.get("rec") == "result" and o.get("ok"):
            return o
    return None


def _decided(rows):
    """今晚已經有定論（skip／result）或送到一半（sending 沒有 result）⇒ True。"""
    return any(o.get("rec") in ("skip", "result", "sending") for o in rows)


# ── 規則需要的歷史 ────────────────────────────────────────────────────

def past_mvs(E, n=tsm_rule.WIN, back_days=90):
    """E 以前最多 n 個美股交易日的 IEX 開盤 5 分走幅（⛔ 不含 E）。"""
    out = []
    d = E - timedelta(days=1)
    stop = E - timedelta(days=back_days)
    while d >= stop and len(out) < n:
        if d.weekday() < 5:
            f = us_feed.first5(SYM, d, feed=FEED)
            if isinstance(f, dict):
                out.append(f["mv_pct"])
        d -= timedelta(days=1)
    return list(reversed(out))


def _hist(E):
    """past_mvs 的快取（一晚算一次；⭐ 開盤前 20 分鐘先暖好，21:35 那一刻不必等下載）。"""
    c = _ST["hist_cache"]
    if c["E"] != E or c["mvs"] is None:
        c.update(E=E, mvs=past_mvs(E))
    return c["mvs"]


def past_rngs(E):
    """【模擬】那條記下的過去每晚「進場到 04:58」振幅%（⛔ 不含 E）。"""
    try:
        c = json.loads(TSM_CTX.read_text(encoding="utf-8"))
        rng = dict(c.get("rng") or {})
    except Exception:
        return []
    return [v for k, v in sorted(rng.items()) if k < str(E)][-tsm_rule.RNG_N:]


def past_sigs(E):
    """
    【模擬】「夜盤跟勢」記下的過去每晚走幅（點，⛔ 不含 E）⇒ (清單, 最新那一晚)。
    ⛔ 跟模擬**同一份**（`trend_ctx.json`，唯讀）：門檻兩邊各算一份就是兩把尺。
    """
    sig = {}
    for i in range(3):                                # ⭐ 2026-11-02：模擬同時在換檔時可能暫時讀不到 ⇒ 再讀，⛔ 不當成沒有歷史
        try:
            sig = dict(json.loads(TREND_CTX.read_text(encoding="utf-8")).get("sig") or {})
            break
        except FileNotFoundError:
            return [], None
        except Exception:
            if i == 2:
                return [], None
            time.sleep(0.2)
    ks = [k for k in sorted(sig) if k < str(E) and isinstance(sig[k], (int, float))]
    return [float(sig[k]) for k in ks][-trend_rule.WIN:], (ks[-1] if ks else None)


def ref_price(E):
    """
    「30 分鐘前那一分鐘」的台指價 ⇒ (價, 用了哪一分鐘 HH:MM)；拿不到 ⇒ (None, None)。
    ⚠️⚠️ **對齊模擬**：模擬的 1 分 K 用**結束時間**標記，面板的 `Today.minute_close`
       用**開始時間**標記（那一分鐘裡最後一筆成交）。模擬的 p0 ＝「標籤 21:10 那根的收盤」
       ＝ 21:09:xx 最後一筆 ⇒ 這裡從 `進場分鐘 − 30 − 1` 開始找。
       往回最多找 `sim_lanes.TREND_TOL`（3）分鐘，跟模擬 `_trend_at` 同一個容忍度。
    ⛔ 拿不到就是拿不到（⛔ 不用更早的價、⛔ 不用現價頂）⇒ 今晚不做。
    """
    return _minute_px(trend_at(E) - timedelta(minutes=trend_rule.LOOKBACK + 1))


def sig_price(E):
    """
    走幅的「現在」那一端 ⇒ (價, 用了哪一分鐘 HH:MM)；拿不到 ⇒ (None, None)。
    ⭐ 2026-11-02：對齊模擬與門檻歷史，用進場分鐘前一分鐘的收盤（模擬標籤 21:40 那根）。
    ⛔ 不准用現價：10-27 現價 +123 過門檻 122.6、同一根收盤 +118 沒過，真單就多做了一筆。
    """
    return _minute_px(trend_at(E) - timedelta(minutes=1))


DAY_CLOSE_MINS = range(13 * 60 + 44, 13 * 60 + 24, -1)   # 13:44 往回找到 13:25（結算日 13:30 收盤也找得到）


def day_close():
    """
    ⭐ 2026-11-23：漲跌停基準（近似當天日盤結算價）＝ 當天日盤最後一分鐘的收盤 ⇒ 價或 None。
    讀的是面板 Today.minute_close（同一個交易日；夜盤重啟時面板會補回 13:25～13:45 那幾根）。
    """
    fn = _CFG["minute_close_fn"]
    if fn is None:
        return None
    for m in DAY_CLOSE_MINS:
        try:
            v = fn(m)
        except Exception:                 # noqa: BLE001
            v = None
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return None


def _minute_px(t):
    """`t` 那一分鐘的收盤，往回最多找 3 分鐘（跟模擬 `_trend_at` 同一個容忍度）。"""
    fn = _CFG["minute_close_fn"]
    if fn is None:
        return None, None
    m0 = t.hour * 60 + t.minute
    for m in range(m0, m0 - 4, -1):                   # TREND_TOL＝3 ⇒ 看 4 個分鐘
        try:
            v = fn(m)
        except Exception:
            v = None
        if isinstance(v, (int, float)) and np.isfinite(v) and v > 0:
            return float(v), "%02d:%02d" % (m // 60, m % 60)
    return None, None


# ── 進場 ─────────────────────────────────────────────────────────────

def _skip(E, why, msg=None, extra=None):
    row = dict({"E": str(E), "rec": "skip", "why": why, "msg": msg or WHY.get(why, why)}, **(extra or {}))
    print("[夜盤自動下單] %s 不送：%s" % (E, row["msg"]), flush=True)
    if why == "cannot":
        # ⭐ 2026-11-23（Benson）：訊號成立卻因為券商／連線送不出去 ⇒ 一定要推手機（⛔ 不准靜靜跳過）
        _push("夜盤訊號成立但沒送出", "%s %s" % (str(E)[5:], row["msg"]))
    return _append(row)


def _push(title, body):
    try:
        import push_note
        push_note.notify_bg(title, body)
    except Exception:                    # noqa: BLE001  ⛔ 通知壞掉不准影響下單
        pass


def _decide(E, now):
    """E 那晚到了該看的時刻 ⇒ 判斷、要送就送。⇒ True＝今晚已有定論（不必再來）。"""
    rows = rows_of(E)
    if _decided(rows):
        return True
    a = arm()
    if not a["on"]:
        _skip(E, "off", a["msg"])
        return True
    m = a["method"]
    # ⛔ 「太晚」照**那一條自己的**時刻算（R 比 T 晚 5 分鐘看）。
    lag = (now - (trend_at(E) if m == "R" else done_at(E))).total_seconds()
    first_try = _ST.get("tried") != E
    _ST["tried"] = E
    if first_try and lag > LATE_S:
        _skip(E, "late", extra={"lag_s": round(lag), "method": m})
        return True
    # ⭐ 2026-09-24 風控規則 B（`risk_cap.py`）：本月自動單真單虧到上限 ⇒ 今晚不送。
    #    ⛔ 月份照**開盤那晚 E** 算（7/31 晚上那一口算 7 月）。T、R 兩條共用這一道。
    # ⭐ 2026-10-14 多口：今晚口數＝lots.night_plan（階梯的 b ＋ 夜盤波動規則 B）；風控上限 400×(a＋b)。
    #    狀態檔不存在 ⇒ b＝1 ⇒ 不管波動高低都是 1 口、上限 800（跟以前一樣）。
    #    ⛔ lots 壞掉（照理不會）⇒ 1 口（少送是安全方向）。預測波動值與門檻記進帳本那一列（之後對帳用）。
    try:
        _lst = lots.read_state()[0]
        cab = lots.cap_lots(_lst, E)
        plan = lots.night_plan(E, _lst)
    except Exception as e:                       # noqa: BLE001
        cab = (1, 1)
        plan = {"qty": broker.QTY, "b": None, "vol": None, "thr": None, "high": None, "last": None,
                "level": None, "rule": None, "why": "口數模組出錯：%s" % str(e)[:60]}
    lp = {"qty": plan.get("qty"), "lots_b": plan.get("b"), "lots_level": plan.get("level"),
          "vol": plan.get("vol"), "vol_thr": plan.get("thr"), "vol_high": plan.get("high"),
          "vol_last": plan.get("last"), "vol_rule": plan.get("rule"), "vol_why": plan.get("why")}
    try:
        rb, rmsg, _rs = risk_cap.blocked(E, lots=cab)
    except Exception as e:                       # ⛔ 風控自己壞掉 ⇒ 不猜，今晚不送
        rb, rmsg = True, "風控算不出本月損益 —— 不猜，今晚不送（%s）" % str(e)[:80]
    if rb:
        _skip(E, "risk_cap", WHY["risk_cap"] + "：" + rmsg, {"method": m})
        return True
    # ⭐ 2026-11-09 延長階梯：超過 10 口但小台開關沒開 ⇒ 壓回 10 口照送（⛔ 不是整晚不送）
    lp["qty"] = broker.fit_qty(lp["qty"])
    if not broker.qty_ok(lp["qty"]):
        _skip(E, "lots_zero", extra=dict(lp, method=m))
        return True
    if m == "R":
        return _decide_trend(E, now, lp)
    first = us_feed.first5_live(SYM, E, feed=FEED, now=now)
    if not isinstance(first, dict):
        if lag < FETCH_UNTIL_S:
            return False                          # 下一輪再問
        _skip(E, "no_us", extra={"method": "T"})
        return True
    mvs, rngs = _hist(E), past_rngs(E)
    if len(mvs) < tsm_rule.MIN_N or len(rngs) < tsm_rule.MIN_N:
        _skip(E, "no_hist", "過去的歷史不夠（走幅 %d 晚、振幅 %d 晚，各要 %d 晚）"
              % (len(mvs), len(rngs), tsm_rule.MIN_N), {"method": "T"})
        return True
    mv = float(first["mv_pct"])
    thr = tsm_rule.threshold(mvs)
    info = {"method": "T", "mv": round(mv, 4), "thr": round(thr, 4),
            "tsm_open": first["open"], "tsm_close": first["close"]}
    if not tsm_rule.is_fast(mv, thr):
        _skip(E, "not_fast", "台積電 ADR 開盤 5 分鐘 %+.2f%%，沒到門檻 %.2f%%" % (mv, thr), info)
        return True
    qf, sf = _CFG["quote_fn"], _CFG["session_fn"]
    px, age = qf() if qf else (None, None)
    if px is None or age is None or age > QUOTE_MAX_AGE or (sf and sf(now) != "night"):
        if now < decide_at(E, "T") + timedelta(seconds=QUOTE_WAIT_S):
            return False                                  # ⭐ 11-12：報價短暫不新鮮 ⇒ 下一輪（0.5 秒後）再看，最多等 QUOTE_WAIT_S
        _skip(E, "no_quote", extra=dict(info, px=px, age=age))
        return True
    px = float(px)
    w = float(round(tsm_rule.width(px, rngs)))
    if not (WIDTH_MIN * px <= w <= WIDTH_MAX * px):
        _skip(E, "bad_width", "框寬 %g 點不合理（進場價 %g）" % (w, px), info)
        return True
    ok, why, _n, px = broker.can_enter_retry(px, True, refresh=lambda: _fresh_quote(now))
    if _n > 1:
        info.update(retry=_n)
    if not ok:
        _skip(E, "cannot", "現在不能進場：%s" % why, info)
        return True
    d = "long" if mv > 0 else "short"
    base = dict(info, dir=d, px=px, pts=w, live=broker.is_live(), **lp)
    _append(dict(base, E=str(E), rec="sending"))          # ⛔ 先落地「送出去了」再送（中斷也看得出來）
    ok, err, pos = broker.enter(d, px, w, sl_points=w, qty=lp["qty"])
    res = dict(base, E=str(E), rec="result", ok=bool(ok), err=err)
    if ok and isinstance(pos, dict):
        res.update(entry=pos.get("entry"), entry_time=pos.get("entry_time"), sl_points=w, tp_points=w)
        res.update(_filled(pos, lp["qty"]))
    out = _append(res)
    if ok:
        _MEM.update(E=E, entry=out)
    print("[夜盤自動下單] %s %s %s：%s" % (E, "做多" if d == "long" else "做空", px,
                                      "已送出" if ok else ("失敗：%s" % err)), flush=True)
    if not ok:
        _push("夜盤送單失敗", "%s %s：%s" % (str(E)[5:], "做多" if d == "long" else "做空", str(err or "券商沒有說原因")[:120]))
    return True


def _trend_sl_after_fill(pos, sl0):
    """
    成交之後把這一口的停損換成「成交價 × 2%、無條件捨去」⇒ 實際用的點數。
    ⛔ 只改 broker 那一口自己的 `sl_points`（拿 broker._lock，跟 `_recover_poll` 同一招）；
    ⛔ 成交價看不懂 ⇒ 留著保守的 sl0（⛔ 不猜）。
    """
    try:
        e = float(pos.get("entry"))
        if not (np.isfinite(e) and e > 0):
            return sl0
        sl = float(math.floor(e * R_SL_PCT))
    except Exception:
        return sl0
    with broker._lock:
        if broker._state.get("position") is pos:
            pos["sl_points"] = sl
    return sl


def _filled(pos, sent):
    """⭐ 多口：帳本那一列的口數欄位 ⇒ qty＝實際成交、qty_sent＝送了幾口（＋各口成交價的高低）。"""
    out = {"qty": pos.get("qty", sent), "qty_sent": sent}
    for k in ("fill_lo", "fill_hi"):
        if pos.get(k) is not None:
            out[k] = pos[k]
    if pos.get("fill_warn"):
        out["fill_unsure"] = True                 # ⭐ 成交口數沒定案（QA 必修 2）⇒ 04:58 認人最多認到送出去的口數
    return out


def _fresh_quote(now):
    """⭐ 2026-11-12：送單前重試等了幾秒 ⇒ 重新拿報價。⇒ (價格, 新不新鮮)；不新鮮／不是夜盤 ⇒ can_enter 會擋「沒有即時報價」。"""
    qf, sf = _CFG["quote_fn"], _CFG["session_fn"]
    px, age = qf() if qf else (None, None)
    live = px is not None and age is not None and age <= QUOTE_MAX_AGE and not (sf and sf(now) != "night")
    return (float(px) if px is not None else None), live


def _decide_trend(E, now, lp=None):
    """
    ⭐ 夜盤跟勢（R）。⛔ 每一道「不做」都落地一列理由，⛔ 不猜。
    訊號 ＝ 進場前一分鐘的收盤 − 30 分鐘前那一分鐘的收盤（點）；門檻 ＝ 過去 40 晚 |走幅| 的第 80 百分位
    （跟【模擬】`sim_lanes.trend_eval` 同一個算法、同一份歷史）。
    ⛔ 不設停利（`tp_points=None` ⇒ broker 一張限價單都不掛、部位標 `no_tp`）；
    ⭐ 停損 ＝ 進場價 × 2%（面板 4Hz 停損迴圈照這一口自己的點數）。
    """
    info = {"method": "R"}
    past, newest = past_sigs(E)
    if len(past) < trend_rule.MIN_N:
        _skip(E, "no_hist", "過去的走幅歷史不夠（%d 晚，要 %d 晚）" % (len(past), trend_rule.MIN_N), info)
        return True
    if newest is None or lots.trading_gap(newest, E) > R_CTX_MAX_AGE_TD:
        _skip(E, "no_hist", "走幅歷史太舊（最新一晚是 %s）—— 面板太久沒開，門檻不可信" % newest,
              dict(info, newest=newest))
        return True
    qf, sf = _CFG["quote_fn"], _CFG["session_fn"]
    px, age = qf() if qf else (None, None)
    if px is None or age is None or age > QUOTE_MAX_AGE or (sf and sf(now) != "night"):
        if now < decide_at(E, "R") + timedelta(seconds=QUOTE_WAIT_S):
            return False                                  # ⭐ 11-12：報價短暫不新鮮 ⇒ 下一輪（0.5 秒後）再看，最多等 QUOTE_WAIT_S
        _skip(E, "no_quote", extra=dict(info, px=px, age=age))
        return True
    px = float(px)
    p0, p0_at = ref_price(E)
    if p0 is None:
        _skip(E, "no_ref", extra=info)
        return True
    p1, p1_at = sig_price(E)
    if p1 is None:
        _skip(E, "no_ref", extra=info)
        return True
    mv = p1 - p0
    thr = trend_rule.threshold(past)
    info.update(mv=round(mv, 1), thr=round(thr, 1), ref=p0, ref_at=p0_at, sig=p1, sig_at=p1_at, newest=newest)
    if not trend_rule.is_fast(mv, thr):
        _skip(E, "not_fast", "台指 30 分鐘走 %+.0f 點，沒到門檻 %.0f 點" % (mv, thr), info)
        return True
    # ⛔⛔ 停損點數**絕對不可以超過成交價的 R_SL_PCT**：面板 `_pos_points()` 有一道上限
    #    （POS_POINTS_MAX_FRAC，⛔ 要 ≥ R_SL_PCT；11-23 兩個一起改成 3%），超過就判成「點數壞了」⇒ **改用手動那套 130 點** ——
    #    一口說好 2% 停損的單會被 130 點洗掉。而「報價 × 2%」在做空滑價（成交比報價低）
    #    或四捨五入進位時就會超過。⇒ 送單時先帶保守的 `sl0`（報價 2% 的 97.5%），
    #    **成交之後**才換成「成交價 × 2%、無條件捨去」（結構上 ≤ 上限）。
    sl0 = float(math.floor(px * R_SL_PCT * R_SL_SAFE))
    if not (WIDTH_MIN * px <= sl0 <= WIDTH_MAX * px):
        _skip(E, "bad_width", "停損 %g 點不合理（進場價 %g）" % (sl0, px), info)
        return True
    # ⭐⭐ 2026-11-23 漲跌停空間保護（Benson 點頭）：順勢方向離漲／跌停剩下的點數 < 停損點數 ⇒ 不做
    _d0 = "long" if mv > 0 else "short"
    _base = day_close()
    lr_ok, lr_why, lr_info = limit_room.check(_d0, px, _base, px * R_SL_PCT)
    info.update(lr_info)
    if not lr_ok:
        _skip(E, "near_limit", lr_why, info)
        return True
    # ⭐ 2026-11-12（Benson 同意）：問不到券商部位 ⇒ 再問（那晚 +664 點就是只問一次漏掉的）
    # ⭐ 2026-11-23：等的時間拉到 150 秒 ⇒ 每次重試都用**現在的價**重驗訊號（離 30 分鐘前那一分鐘還是同方向、還過門檻）
    #    ＋漲跌停空間也用現價重驗（等的時候可能往停板衝）
    _sgn = 1.0 if mv > 0 else -1.0

    def _still(q, p0=p0, thr=thr, sgn=_sgn, d0=_d0, base=_base):
        m2 = float(q) - float(p0)
        if not (m2 * sgn > 0 and trend_rule.is_fast(m2, thr)):
            return False, "現在離 %s 那一分鐘只剩 %+.0f 點，沒到門檻 %.0f 點" % (p0_at, m2, thr)
        ok2, why2, _i = limit_room.check(d0, q, base, float(q) * R_SL_PCT)
        return (True, None) if ok2 else (False, why2)
    ok, why, _n, px = broker.can_enter_retry(px, True, refresh=lambda: _fresh_quote(now), valid=_still)
    if _n > 1:
        info.update(retry=_n)
    if not ok:
        _skip(E, "cannot", "現在不能進場：%s" % why, info)
        return True
    d = "long" if mv > 0 else "short"
    # ⭐ 2026-10-14：lp ＝ 今晚的口數與預測波動（_decide 算好傳進來；沒傳 ⇒ 1 口，舊呼叫法）
    lp = lp or {"qty": broker.QTY}
    base = dict(info, dir=d, px=px, pts=sl0, live=broker.is_live(), **lp)
    _append(dict(base, E=str(E), rec="sending"))          # ⛔ 先落地「送出去了」再送（中斷也看得出來）
    sent_at = time.time()
    _seq0 = broker.order_seq()
    ok, err, pos = broker.enter(d, px, None, sl_points=sl0, qty=lp["qty"])
    res = dict(base, E=str(E), rec="result", ok=bool(ok), err=err)
    if not ok and broker.order_seq() == _seq0:
        res.update(unsent=True, qty_sent=0)          # ⭐ 11-12：確定一張都沒送出 ⇒ ⛔ 不留「可能成交」線索
    elif not ok:
        # ⭐ 2026-11-05（Benson 同意健檢建議）：送出去了卻沒看到成交（回報慢／查不到）⇒ 留下「可能成交」的線索，
        #    之後對帳撿到一口對得上的部位就接手（adopt_check），⛔ 不讓它變成沒人顧 04:58 的手動單。
        res.update(maybe_filled=True, qty_sent=lp["qty"], sent_at=sent_at)
        _MEM.update(E=E, maybe=res)
    sl = sl0
    if ok and isinstance(pos, dict):
        sl = _trend_sl_after_fill(pos, sl0)
        res.update(entry=pos.get("entry"), entry_time=pos.get("entry_time"),
                   sl_points=sl, tp_points=None, no_tp=True)
        res.update(_filled(pos, lp["qty"]))
    out = _append(res)
    if ok:
        _MEM.update(E=E, entry=out)
    print("[夜盤自動下單] %s 夜盤跟勢 %s %s %d 口（停損 %g 點、不設停利）：%s" % (
        E, "做多" if d == "long" else "做空", px, lp["qty"], sl,
        "已送出" if ok else ("失敗：%s" % err)), flush=True)
    if not ok:
        _push("夜盤送單失敗", "%s %s：%s" % (str(E)[5:], "做多" if d == "long" else "做空", str(err or "券商沒有說原因")[:120]))
    return True


# ── 04:58 平倉（⛔ 只平自己那一口）────────────────────────────────────

def claims(pos, ent):
    """
    ⭐ QA r3 必修 2：撿回來的部位對不對得上今晚帳本那一筆（**只看證據**，不看部位上掛的旗子）：
    方向一樣、進場價 ±EOD_PX_TOL（多口而且帳本有各口成交價高低 ⇒ 落在那個區間 ±EOD_PX_TOL）、
    口數不超過那一筆實際成交的口數（成交口數沒定案 ⇒ 送出去的口數）。
    """
    if not isinstance(pos, dict) or not isinstance(ent, dict) or pos.get("dir") != ent.get("dir"):
        return False
    try:
        pe, e = float(pos.get("entry")), float(ent.get("entry"))
    except (TypeError, ValueError):
        return False
    lo = hi = e
    fl, fh = ent.get("fill_lo"), ent.get("fill_hi")
    if isinstance(fl, (int, float)) and isinstance(fh, (int, float)) and fl <= e <= fh:
        lo, hi = float(fl), float(fh)
    if not (lo - EOD_PX_TOL <= pe <= hi + EOD_PX_TOL):
        return False
    q = pos.get("qty")
    own = ent.get("qty") if isinstance(ent.get("qty"), int) and not isinstance(ent.get("qty"), bool) else 1
    if ent.get("fill_unsure") and isinstance(ent.get("qty_sent"), int):
        own = max(own, ent["qty_sent"])
    return isinstance(q, int) and 1 <= q <= own


def looks_ours(pos, ent):
    if not isinstance(pos, dict) or not isinstance(ent, dict):
        return False
    if pos.get("handover") or pos.get("multi_unknown"):
        # ⭐ QA r2 必修 1：程式開的那幾口已經出場、剩下的是他加碼的（handover）／重啟後分不出是誰的 ⇒ ⛔ 04:58 不碰
        #    （舊版只比方向＋進場價：他加碼的價錢差不多 ⇒ 04:58 把他的口數平掉，QA N1）
        return False
    if pos.get("touched"):
        # ⭐ 2026-10-14 QA 必修 3：我們的多口部位上他自己加碼過（broker 用委託單明細認出來的）⇒ 混在一起 ⇒ ⛔ 04:58 不碰
        #    （跟日盤收盤同一條「寧可不平」；停損照樣只平我們剩下的口數）。只有多口部位會被標，一口那條不受影響。
        return False
    try:
        # ⭐ 2026-11-06 混搭進場一腿晚回報、併進來之後進場價重新加權過 ⇒ 改比帳本那一刻的價（entry0，broker 留的）
        pe = pos.get("entry0") if (pos.get("late_leg") and pos.get("entry0") is not None) else pos.get("entry")
        return (pos.get("dir") == ent.get("dir")
                and abs(float(pe) - float(ent.get("entry"))) <= EOD_PX_TOL)
    except Exception:
        return False


EOD_QUERY_GAP = 5.0
EOD_LATE_GAP = 300.0
_EODQ = {"at": 0.0, "pending": None}


def _eod(E, now):
    """⇒ True＝這一晚的收盤平倉有定論了。（外層：問了券商但還沒定論 ⇒ 記下時間，EOD_QUERY_GAP 秒內不再問）"""
    _EODQ["pending"] = None
    done = _eod_inner(E, now)
    if not done and _EODQ.get("pending") is not None:
        _EODQ["at"] = _EODQ["pending"]
    return done


def _eod_inner(E, now):
    """⇒ True＝這一晚的收盤平倉有定論了。"""
    rows = rows_of(E)
    if any(o.get("rec") == "eod" for o in rows):
        return True
    ent = _entry_of(rows)
    if ent is None:
        return True                                   # 今晚沒開出部位 ⇒ 沒事
    start = eod_from(_ent_qty(ent))                 # ⭐ 11-12：≥ 5 口 04:50、其他 04:58
    hm = "%02d:%02d" % start[:2]
    if now.hour < 5 and not _in(now, start, (5, 0, 0)):
        return False                                  # 還沒到這一筆的平倉時刻
    # ⭐ 2026-11-02：跟日盤收盤同一個作法，問券商不信記憶體 —— 04:58 剛重啟時記憶體是空的，
    #    舊版會把還開著的部位寫成「已經沒有部位」然後收工，留倉到 08:45 都沒有停損。
    # ⭐ 2026-11-29 查詢預算：這支每 0.5 秒被叫；問不到／剛結算要再看那幾種情況會一路問到 04:59:50
    #    （最多兩百多次收費查詢）⇒ 兩次問券商之間至少隔 EOD_QUERY_GAP 秒。
    #    ⚠️ 用傳進來的 now（測試、重播可控）；只有「問了、但還沒定論（回 False）」才起算間隔。
    _ts = now.timestamp()
    if broker.is_live() and 0 <= _ts - _EODQ["at"] < EOD_QUERY_GAP:
        return False
    _EODQ["pending"] = _ts if broker.is_live() else None
    pos = broker.reconcile() if broker.is_live() else broker._state.get("position")
    if pos == "unknown":
        if _in(now, start, EOD_UNTIL):
            return False                              # 問不到 ≠ 沒有部位 ⇒ 下一輪再問
        msg = hm + " 問不到券商部位 —— 請立刻自己到大戶投確認有沒有部位"
        _append({"E": str(E), "rec": "eod", "why": "failed", "msg": msg})
        _ST["eod_alarm"] = msg
        return True
    if pos is None:
        if (_ST.get("eod_shell") == E or broker.recent_unclean()) and _in(now, start, EOD_UNTIL):
            # ⭐ 2026-11-06 第六輪品管 #2：空殼剛結算（晚到那一腿逾時才當成結束）⇒「沒有部位」不一定是真的：
            #    那一腿可能晚一點才出現在券商上 ⇒ ⛔ 先不定案 flat，04:59:50 前每一輪再問；出現了就照撿回部位平掉
            return False
        _append({"E": str(E), "rec": "eod", "why": "flat", "msg": hm + " 已經沒有部位（之前已停利或停損）"})
        return True
    if broker.own_shell(pos):
        _ST["eod_shell"] = E                       # 第六輪品管 #2：記下這一晚碰過空殼（結算後「沒有部位」先不定案）
    done = _trip_recorded(E, ent)
    if done:
        # ⭐ QA r2 必修 1：成績單裡已經有今晚這一趟（停損／停利已經出場）⇒ 現在券商上的不是那一口 ⇒ ⛔ 不碰
        #    （跟日盤收盤 _already_closed 同一道）
        _append({"E": str(E), "rec": "eod", "why": "done_elsewhere",
                 "msg": "今晚那一筆已經出場（%s %s）；現在的部位不是它 ⇒ ⛔ 不碰" % (
                     done.get("exit_time") or "?", done.get("reason") or "")})
        return True
    if not looks_ours(pos, ent):
        _append({"E": str(E), "rec": "eod", "why": "not_ours",
                 "msg": hm + " 的部位不是夜盤自動下單那一口 ⇒ ⛔ 不碰"})
        return True
    if time.time() - _ST["eod_try_at"] < EOD_RETRY_S:
        return False
    _ST["eod_try_at"] = time.time()
    ok, err = broker.close("night_eod")
    if ok:
        _append({"E": str(E), "rec": "eod", "why": "closed", "msg": hm + " 平倉完成"})
        print("[夜盤自動下單] %s %s 平倉完成" % (E, hm), flush=True)
        return True
    print("⚠️ [夜盤自動下單] %s %s 平倉沒成功：%s（%g 秒後再試）" % (E, hm, err, EOD_RETRY_S), flush=True)
    if not _in(now, start, EOD_UNTIL):
        msg = hm + " 平不掉（%s）—— 請立刻自己到大戶投平倉" % err
        _append({"E": str(E), "rec": "eod", "why": "failed", "msg": msg})
        _ST["eod_alarm"] = msg
        return True
    return False


def _eod_late(now):
    """
    ⭐ 2026-11-02：04:58~05:00 面板沒開 ⇒ `step()` 過了 05:00 認不得昨晚，部位留著卻沒有任何一列。
    05:00~08:45 補看一次：今晚有開部位、沒有 eod 那一列 ⇒ 問券商，還有部位就落地 `missed` 並發警告。
    ⛔ 這段時間沒開盤，只警告不送單。
    """
    if not (5 <= now.hour and now.time() < EOD_LATE_UNTIL):
        return
    E = evening_of(now.replace(hour=4, minute=59))
    if E is None or _DONE["eod"] == E:
        return
    rows = rows_of(E)
    ent = _entry_of(rows)
    if ent is None or any(o.get("rec") == "eod" for o in rows):
        _DONE["eod"] = E
        return
    # ⭐ 2026-11-30（品管 3）：問不到就每 0.5 秒重問到 08:45 ⇒ 兩次之間至少 EOD_LATE_GAP 秒
    if broker.is_live() and 0 <= now.timestamp() - _EODQ.get("late_at", 0.0) < EOD_LATE_GAP:
        return
    _EODQ["late_at"] = now.timestamp()
    pos = broker.reconcile() if broker.is_live() else broker._state.get("position")
    if pos == "unknown":
        return                                        # 面板剛開、還沒連上 ⇒ 下一輪再問
    _DONE["eod"] = E
    if pos is None:
        _append({"E": str(E), "rec": "eod", "why": "flat", "msg": "04:58 面板沒開；現在券商已經沒有部位"})
    elif _trip_recorded(E, ent):
        _append({"E": str(E), "rec": "eod", "why": "done_elsewhere", "msg": "今晚那一筆已經出場；現在的部位不是它 ⇒ ⛔ 不碰"})
    elif not looks_ours(pos, ent):
        _append({"E": str(E), "rec": "eod", "why": "not_ours", "msg": "04:58 面板沒開；現在的部位不是夜盤自動下單那一口 ⇒ ⛔ 不碰"})
    else:
        msg = "04:58 面板沒開，夜盤部位沒有平掉 —— 08:45 開盤前請決定，要自己到大戶投平倉"
        _append({"E": str(E), "rec": "eod", "why": "missed", "msg": msg})
        _ST["eod_alarm"] = msg
        print("⚠️ [夜盤自動下單] %s %s" % (E, msg), flush=True)


def eod_alarm():
    """夜盤收盤沒平掉、部位還在 ⇒ 給畫面與手機的那一句；沒事 ⇒ None。"""
    return _ST.get("eod_alarm") if broker._state.get("position") is not None else None


def _trip_recorded(E, ent):
    """
    成績單（broker.TRADE_DIR，E 與 E＋1 兩天）裡有沒有今晚這一趟 ⇒ 那一列或 None。
    對得上 ＝ 方向一樣、進場價 ±EOD_PX_TOL、進場時間一樣（兩邊都有的話）。⛔ 讀不到就當沒有（照舊往下判）。
    """
    if not isinstance(ent, dict):
        return None
    try:
        e = float(ent.get("entry"))
    except (TypeError, ValueError):
        return None
    t = ent.get("entry_time")
    for d in (E, E + timedelta(days=1)):
        f = broker.TRADE_DIR / ("%s.jsonl" % d)
        try:
            lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
                re_ = float(r.get("entry"))
            except Exception:                         # noqa: BLE001
                continue
            if r.get("dir") != ent.get("dir") or abs(re_ - e) > EOD_PX_TOL:
                continue
            if t and r.get("entry_time") and r["entry_time"] != t:
                continue
            return r
    return None


# ── 重啟撿回部位 ──────────────────────────────────────────────────────

def _multi_meta(ent):
    """⭐ 2026-10-14 多口：帳本記的是多口 ⇒ 補回「開了幾口、成交均價」（broker 平倉每張最多送幾口）。一口 ⇒ {}（行為照舊）。"""
    q = ent.get("qty")
    qs = ent.get("qty_sent")
    # ⭐ 2026-11-06 第二輪品管 QA2-8：_eq_ok（⛔ 不看小台開關；開關關掉後仍認得混搭開的口數）
    if ent.get("fill_unsure") and isinstance(qs, int) and not isinstance(qs, bool) and broker._eq_ok(qs):
        q = max(q if isinstance(q, int) and not isinstance(q, bool) else 1, qs)   # ⭐ 成交口數沒定案 ⇒ 最多認到送出去的
    if isinstance(q, int) and not isinstance(q, bool) and q > 1:
        out = {"entry_qty": q}
        if isinstance(ent.get("entry"), (int, float)):
            out["entry_fill"] = float(ent["entry"])
        return out
    return {}


def recover_meta(pos):
    """
    ⚠️ 會在 4Hz 主迴圈上被呼叫（broker.RECOVER_HOOK 的鏈子）。⛔ 只讀記憶體、⛔ 不丟例外。
    是今晚夜盤自動下單那一口 ⇒ 回它自己的停損／停利點數；不是 ⇒ None（交給日盤那一支判斷）。
    """
    try:
        ent = _MEM.get("entry")
        if ent and looks_ours(pos, ent) and _mem_evening(datetime.now()) == _MEM.get("E"):
            # ⭐ 夜盤跟勢那一口沒有停利（tp_points=None）⇒ 補回 `no_tp`，⛔ 不可以 float(None)
            #    （丟例外 ⇒ broker 把它判成 unmatched ⇒ 停損掉回手動 130 點）。
            if ent.get("tp_points") is None:
                out = {"sl_points": float(ent["sl_points"]), "no_tp": True, "sl_src": "nightfire"}
            else:
                out = {"sl_points": float(ent["sl_points"]), "tp_points": float(ent["tp_points"]),
                       "sl_src": "nightfire"}
            out.update(_multi_meta(ent))
            return out
        q = pos.get("qty") if isinstance(pos, dict) else None
        if (ent and _mem_evening(datetime.now()) == _MEM.get("E") and isinstance(q, int) and q > 1
                and (_multi_meta(ent) or (isinstance(ent.get("qty_sent"), int) and ent["qty_sent"] > 1))):
            # ⭐ QA r2 必修 4：今晚開的是多口、撿回來的也是多口、卻對不上（落地的狀態也沒補回）⇒ 分不出是誰的
            #    ⇒ ⛔ 不准退到一口的迴圈去平 ⇒ 不平、示警
            return {"sl_src": "unmatched", "multi_unknown": True, "unknown_src": "ledger",
                    "sl_warn": "撿回來的這筆（%d 口）對不上今晚夜盤自動下單開的多口 —— 分不出哪幾口是你的，"
                               "04:58 與停損都不會幫你平，請自己到大戶投處理" % q}
    except Exception:
        return None
    return None


def _recover_poll():
    """
    ⚠️ 工作執行緒（⛔ 不是主迴圈）：重啟撿回來的部位若是今晚這一口、而停損還沒換成它自己的點數
    （主迴圈上 recover_meta 那一刻記憶體還沒讀到帳本 ⇒ 被日盤那支判成手動 130），在這裡補正。
    """
    try:
        broker.resolve_shrink()              # ⭐ QA r4（G3）：重啟時口數變少的那筆 ⇒ 在工作執行緒跟已實現損益對帳
    except Exception:                        # noqa: BLE001
        pass
    pos = broker._state.get("position")
    ent = _MEM.get("entry")
    if isinstance(pos, dict) and pos.get("recovered") and not ent:
        ent = _adopt(pos)
    if not isinstance(pos, dict) or not pos.get("recovered") or not ent:
        return
    # ⭐ QA r3 必修 2：日盤那支先跑、把今晚這筆標成「分不出」（它只看得到日盤帳本）⇒ 對得上今晚帳本就由這裡蓋回來。
    #    ⛔ 只蓋「帳本對不上」那一種（unknown_src=ledger）；落地檔比出「停機期間有變化」的（meta）⛔ 不蓋。
    over = bool(pos.get("multi_unknown") and pos.get("unknown_src") == "ledger" and claims(pos, ent))
    if pos.get("sl_src") in ("nightfire", "meta") or not (looks_ours(pos, ent) or over):
        return
    with broker._lock:
        if broker._state.get("position") is pos:
            if ent.get("tp_points") is None:              # 夜盤跟勢：不設停利
                pos.update(sl_points=float(ent["sl_points"]), no_tp=True, sl_src="nightfire")
                pos.pop("tp_points", None)
            else:
                pos.update(sl_points=float(ent["sl_points"]), tp_points=float(ent["tp_points"]),
                           sl_src="nightfire")
            pos.update(_multi_meta(ent))
            pos.pop("sl_warn", None)
            if over:
                pos.pop("multi_unknown", None)
                pos.pop("unknown_src", None)
    print("[夜盤自動下單] 重啟後撿回今晚那一口：%s %g 點（從帳本補回來）" % (
        "停損（不設停利）" if ent.get("tp_points") is None else "停損停利", ent["sl_points"]), flush=True)


ADOPT_WINDOW_S = 600     # 送單失敗後多久內撿到的部位才算「可能是那一張」
ADOPT_PX_TOL = 60.0      # 成交價離送單當下的報價最多差幾點（範圍市價的滑價上限之內）


def adopt_check(pos, maybe, now_ts=None):
    """純函式：撿回來的部位是不是那一張「記成失敗」的單成交出來的。⇒ (是嗎, 原因)。"""
    if not isinstance(pos, dict) or not isinstance(maybe, dict) or not maybe.get("maybe_filled"):
        return False, "沒有可疑的那一張"
    now_ts = time.time() if now_ts is None else now_ts
    if pos.get("dir") != maybe.get("dir"):
        return False, "方向不一樣"
    try:
        if now_ts - float(maybe.get("sent_at")) > ADOPT_WINDOW_S:
            return False, "離送單太久"
        if abs(float(pos.get("entry")) - float(maybe.get("px"))) > ADOPT_PX_TOL:
            return False, "價差太大"
    except (TypeError, ValueError):
        return False, "缺價格或時間"
    q, qs = pos.get("qty"), maybe.get("qty_sent")
    if not (isinstance(q, int) and isinstance(qs, int) and 1 <= q <= qs):
        return False, "口數對不上"
    return True, None


def _adopt(pos):
    """⚠️ 工作執行緒：今晚那張「記成失敗」的單其實成交了 ⇒ 補寫一列 result ok（adopted），之後 04:58／停損照常。"""
    E = _MEM.get("E")
    maybe = _MEM.get("maybe")
    if E is None:
        return None
    if maybe is None:
        for o in reversed(rows_of(E)):
            if o.get("rec") == "result" and not o.get("ok") and o.get("maybe_filled"):
                maybe = o
                break
        _MEM["maybe"] = maybe or {}
    ok, _why = adopt_check(pos, maybe)
    if not ok:
        return None
    sl = _trend_sl_after_fill(pos, float(maybe.get("pts") or 0)) if maybe.get("method") == "R" \
        else float(maybe.get("pts") or 0)
    row = {k: v for k, v in maybe.items() if k not in ("ok", "err", "maybe_filled", "rec")}
    row.update(E=str(E), rec="result", ok=True, adopted=True, entry=pos.get("entry"),
               entry_time=pos.get("entry_time"), qty=pos.get("qty"), sl_points=sl,
               tp_points=None, no_tp=True,
               msg="送單當下記成失敗，之後對帳確認其實成交了 ⇒ 接手（停損 %g 點、04:58 照常平倉）" % sl)
    out = _append(row)
    _MEM.update(entry=out, maybe={})
    print("[夜盤自動下單] %s" % row["msg"], flush=True)
    return out


# ── 工作執行緒 ────────────────────────────────────────────────────────

_DONE = {"decide": None, "eod": None, "warm": None, "lwarm": None}


def step(now=None):
    """一輪。⛔ 永遠不往外丟例外。"""
    try:
        now = now or datetime.now()
        E = evening_of(now)
        if E is None:
            _eod_late(now)
            Ep = _mem_evening(now)
            if Ep is not None:
                # ⭐ 2026-11-05：白天也要認得「昨晚沒平掉的那一口」（⛔ 04:58 已經有定論的那晚不認）
                if _MEM.get("E") != Ep:
                    rows = rows_of(Ep)
                    settled = any(o.get("rec") == "eod" and o.get("why") in _EOD_SETTLED for o in rows)
                    _MEM.update(E=Ep, entry=None if settled else _entry_of(rows), maybe=None)
                _recover_poll()
            return
        if _MEM.get("E") != E:
            _MEM.update(E=E, entry=_entry_of(rows_of(E)))
        _recover_poll()
        if _DONE["warm"] != E and now.hour >= 15 and now >= done_at(E) - timedelta(minutes=20):
            _DONE["warm"] = E
            a0 = arm()
            if a0["on"] and a0["method"] == "T":
                _hist(E)                                  # 暖快取（會下載當月 IEX 檔）
        # ⭐ 2026-10-14 夜盤波動規則 B：先把夜盤振幅讀好（tmf_1min.csv 約 40 MB），21:35／21:40 那一刻只用快取。
        #    ⭐ QA 必修 1：①**開關開著才暖**、而且跟上面那段分開記 ⇒ 他 21:30 才打開開關也會補暖；
        #    ② 在 lots 自己的背景執行緒讀 ⇒ ⛔ 不擋這條工作執行緒（判斷／送單不等它）；
        #    ③ 今晚 b ≤ 1（1＋1）⇒ ⛔ 根本不讀（1 口不看振幅）。
        # ⭐ 2026-11-12 稽核：上一次讀失敗（lots._AMP 有 err、沒快取）⇒ 判斷時刻之前每 60 秒再暖一次（⛔ 舊版一晚只暖一次）
        _rewarm = (_DONE["lwarm"] == E and lots._AMP.get("key") is None and lots._AMP.get("err")
                   and time.time() - _DONE.get("lwarm_at", 0.0) >= 60 and now < trend_at(E))
        if ((_DONE["lwarm"] != E or _rewarm) and now.hour >= 15 and now >= done_at(E) - timedelta(minutes=20)
                and arm()["on"]):
            _DONE["lwarm"] = E
            _DONE["lwarm_at"] = time.time()
            try:
                if lots.base_lots(None, E)[1] >= 2:
                    lots.warm_night(E)
            except Exception:                     # noqa: BLE001  ⛔ 暖不到 ⇒ 送單時照規則 B 的「不知道」＝ max(1, b−1)（見 night_plan）
                pass
        # ⭐ 判斷時刻看**現在開著的那一條**（T 21:35:03／R 21:40:01）；關著就照 T 的時刻記「關著」。
        #   ⚠️ 開關是每一輪重讀的：21:35~21:40 之間從 R 換成 T ⇒ T 那一刻已過 ⇒ 走「太晚」不補單。
        if _DONE["decide"] != E and now.hour >= 15 and now >= decide_at(E, "T"):   # T 是最早的那一刻
            a1 = arm()
            if now >= decide_at(E, a1["method"] if a1["on"] else "T"):
                if _decide(E, now):
                    _DONE["decide"] = E
        if _DONE["eod"] != E and now.hour < 5 and _in(now, EOD_EARLY_FROM, (5, 0, 0)):
            if _eod(E, now):
                _DONE["eod"] = E
    except Exception as e:
        _ST["errors"] += 1
        _ST["last_err"] = str(e)[:200]
        _ST["last_err_at"] = datetime.now().isoformat(timespec="seconds")
        if _ST["errors"] <= 3:
            print("⚠️ [夜盤自動下單] 出錯（已吞掉，第 %d 次）：%s" % (_ST["errors"], _ST["last_err"]), flush=True)


def _worker():
    while True:
        step()
        time.sleep(POLL_S)


def configure(quote_fn, session_fn, minute_close_fn=None):
    """`minute_close_fn(分鐘索引)` ⇒ 那一分鐘最後一筆成交價（夜盤跟勢要 30 分鐘前的價）；沒接 ⇒ R 一律不做。"""
    _CFG.update(quote_fn=quote_fn, session_fn=session_fn, minute_close_fn=minute_close_fn)


def start():
    if _ST["started"]:
        return
    _ST["started"] = True
    E = evening_of(datetime.now())
    if E is not None:
        _MEM.update(E=E, entry=_entry_of(rows_of(E)))     # ⛔ 先讀好，重啟撿回部位時 recover_meta 才認得
    threading.Thread(target=_worker, daemon=True, name="night_fire").start()


# ── 畫面（唯讀）───────────────────────────────────────────────────────

# 每一條做法那句話的**正本**（畫面上的單選清單、確認條都讀這裡）。
RULE_LINE = {
    "T": ("美股開盤第一根 5 分 K 台積電 ADR 走幅 ≥ 過去 %d 晚的 %g 成 ⇒ 順勢做台指 1 口；"
          "停利停損 ＝ 進場價 × 過去 %d 晚振幅平均；04:58 平（5 口以上 04:50）"
          % (tsm_rule.WIN, tsm_rule.PCTL / 10, tsm_rule.RNG_N)),
    "R": ("美股開盤後 %d 分鐘，台指前 %d 分鐘走幅 ≥ 過去 %d 晚的 %g 成 ⇒ 順勢做台指 1 口；"
          "不設停利、停損 ＝ 進場價的 %g%%；04:58 平（5 口以上 04:50）"
          % (trend_rule.ENTRY_OFFSET, trend_rule.LOOKBACK, trend_rule.WIN,
             trend_rule.PCTL / 10, R_SL_PCT * 100)),
}

_GAP_THR = {"E": None, "thr": None}


def trend_gap(E, now, a, recent):
    """
    ⭐ 2026-10-21（Benson）：夜盤跟勢 21:40 判定**之前**，「走勢」那一行即時跑 ——
    現在走了幾點／門檻幾點（像日盤快攻 09:03:30 前那樣）。⇒ dict 或 None。
    ⛔ **唯讀、零寫檔**：門檻、參考價、現價都走 `_decide_trend` 同一組函式（⛔ 不准第二把尺）；
       門檻每晚只讀一次 trend_ctx.json（記在記憶體）。
    ⛔ 只是「目前的數字」，⛔ 定論照舊在判定那一刻寫進帳本；有定論以後這裡就不端。
    """
    if not E or not a.get("on") or a.get("method") != "R":
        return None
    if any(str(o.get("E")) == str(E) for o in recent):
        return None                                   # 已經判過了，定論在帳本那一列
    t_at = trend_at(E)
    t0 = t_at - timedelta(minutes=trend_rule.LOOKBACK)
    if not (t0 <= now < t_at):
        return None
    if _GAP_THR["E"] != E:
        past, _ = past_sigs(E)
        _GAP_THR.update(E=E, thr=trend_rule.threshold(past) if len(past) >= trend_rule.MIN_N else None)
    thr = _GAP_THR["thr"]
    p0, p0_at = ref_price(E)
    qf = _CFG["quote_fn"]
    px, age = qf() if qf else (None, None)
    if thr is None or p0 is None or px is None or age is None or age > max(QUOTE_MAX_AGE, 15):   # 畫面用 ⇒ 放寬到 15 秒
        return None
    mv = float(px) - p0
    return {"now_pts": round(mv, 1), "need_pts": round(thr, 1), "ref": p0, "ref_at": p0_at,
            "at": t_at.strftime("%H:%M")}


def state(now=None):
    now = now or datetime.now()
    a = arm()
    E = evening_of(now) or (now.date() if now.weekday() < 5 else None)
    recent = []
    for f in sorted(NF_DIR.glob("*.jsonl"))[-2:] if NF_DIR.exists() else []:
        if not _MONTH_RE.match(f.name):
            continue
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                o = json.loads(ln)
            except Exception:
                continue
            if o.get("rec") in ("skip", "result", "eod"):
                recent.append(o)
    # ⛔⛔ `flag_exists` ≠ `on`（2026-09-23 補畫面上的開關時加）：開關檔**存在但內容看不懂**
    #    （UTF-16／打錯字）時 `on` 是 False，但那個檔還在 ⇒ 面板上那顆「關閉」鈕的顯示條件
    #    要看**這一個**，⛔ 不是 `on` —— 看 `on` 的話壞掉的開關檔他關不掉，
    #    而「關」永遠是安全方向（日盤 2026-09-09 lab-qa Q9 已經踩過同一個坑）。
    #    ⚠️ `exists` 是這個模組對開關檔**唯一被允許的四個動作之一**（test_night_fire.py ⑦）。
    # ⛔ `method`＝現在開關檔裡是哪一條（關著是 None）。v3 驗收（2026-09-23）抓到少了這一欄：
    #    畫面上「目前在跑」標不出來、點目前那一條會跳出「從（空白）換成…」的確認條、
    #    而「不設停損」那句揭露（nfNoSL）結構上永遠不會出現。⛔ 前端不准自己照代號猜。
    # ⚠️ `name`／`rule` 是**舊紀錄的預設**（2026-09-23 以前的列沒有 `method`，一律是台積電快攻）；
    #    每一條自己的說明在 `rules`（⛔ 規則那句話的正本就在這裡，前端不准寫第二份）。
    rules = {"T": RULE_LINE["T"], "R": RULE_LINE["R"]}
    return {"ok": True, "on": a["on"], "method": a["method"], "msg": a["msg"],
            "live": broker.is_live(),
            "flag_exists": ARM_FLAG.exists(), "flag": ARM_FLAG.name,
            "name": METHOD_NAME["T"],
            "rule": rules["T"], "rules": rules,
            "tonight": ({"E": str(E), "look_at": look_at(E, a["method"] if a["on"] else "T")}
                        if E else None),
            "warn": "⚠️ 停損靠面板：夜盤有部位時面板要整晚開著、電腦不能睡",
            "how_on": "要開：在【自動下單】最底下的「開關」選一條做法（或在 tools\\shioaji 建 "
                      "NIGHT_ORDERS_ON，內容寫 T 或 R）",
            "recent": recent[-10:][::-1], "errors": _ST["errors"], "last_err": _ST["last_err"],
            "gap": _gap_safe(E, now, a, recent)}


def _gap_safe(E, now, a, recent):
    try:
        return trend_gap(E, now, a, recent)
    except Exception:                       # noqa: BLE001 —— 畫面用的數字，壞了就不端（⛔ 不拖垮 state）
        return None
