# -*- coding: utf-8 -*-
"""
⭐ 2026-10-21【帳戶】金流明細（Benson：「帳戶那邊要有金流明細，實際的錢扣多少加多少」）。

⛔⛔ **唯讀、純函式**：只吃三份已經在硬碟上的紀錄，⛔ 不問券商、⛔ 不寫任何檔。
  ・equity/YYYY.jsonl   每天 14:00 一列（equity／deposit／settle_pl／fee／tax）—— **錢的正本**
  ・real_trades/D.jsonl 每一筆真單（每口點數、口數、進出場）—— 檔名＝出場那天
  ・autofire／nightfire 帳本 —— 只拿來對「這筆是哪一個策略送的」

一天的帳：
  當天淨額   ＝ 今天權益 − 前一天權益 − 當天出入金（出入金走 goal.eff_deposit：券商漏寫的也推得出來）
  交易金額   ＝ Σ 每口點數 × 口數 × 10（微台一點 10 元）
  手續費＋稅 ＝ 交易金額 − 當天淨額（⇒ **用券商的錢倒推**，⛔ 不用費率估）
  ⚠️ 倒推出來的費稅跟費率估的差超過 FEE_TOL ⇒ 那一天標「對不起來」＋差多少（⛔ 不靜靜吞掉）。
⛔ 週末那幾列券商會把上一個交易日的 settle_pl／fee 原封不動再給一次 ⇒ ⛔ 不拿 settle_pl 加總，只看權益差。
"""
import json
from datetime import date

PT_VALUE = 10                      # 微台一點 10 元
FEE_SIDE = 18                      # 手續費：單邊每口 18 元（他的費率）
FEE_SIDE_MXF = 25                  # ⭐ 2026-11-06 小台手續費：單邊每口（一口小台合約）25 元
MINI_RATIO = 5                     # ⭐ 2026-11-06 一口小台＝5 口微台等值（＝ broker.RATIO["MXF"]；這支⛔ 不 import broker）
TAX_RATE = 0.00002                 # 期交稅 十萬分之二（單邊，契約價值 ＝ 點數 × 10）
FEE_TOL = 30                       # 元。倒推的費稅跟費率估的差超過這個 ⇒ 標對不起來

CAND_NAME = {"fast": "快攻", "orb": "開箱", "rev": "純回馬"}
NIGHT_NAME = {"R": "跟勢", "T": "台積電快攻"}
WHY = {"tp": "停利", "sl": "停損", "eod": "收盤平", "night_eod": "夜盤收盤平"}
WEEK = "一二三四五六日"


def _num(v):
    return float(v) if isinstance(v, (int, float)) else None


def est_fee(t):
    """
    費率估的這一筆來回手續費＋稅（只拿來判斷對不對得起來）。
    ⭐ 2026-11-06 小台／混搭：成績單的 qty 是**微台等值**（1 小台＝5）。手續費照**合約口數**收（小台單邊 25 元／口、
       微台 18 元／口）⇒ 依成績單的 product／mix 分開算；稅跟契約價值成正比 ⇒ 照等值算（算法一個字都沒變）。
       ⛔ 沒有 product 的舊紀錄、或 product＝TMF ⇒ 跟以前一模一樣（每等值口 18×2）。
    """
    q = int(t.get("qty") or 1)
    tax = sum(round((_num(t.get(k)) or 0) * PT_VALUE * TAX_RATE) for k in ("entry", "exit"))
    prod = t.get("product")
    if prod == "MXF":
        return -(-q // MINI_RATIO) * 2 * FEE_SIDE_MXF + q * tax
    if prod == "MIX" and isinstance(t.get("mix"), dict):
        mq = int(t["mix"].get("MXF") or 0)
        tq = int(t["mix"].get("TMF") or 0)
        return -(-mq // MINI_RATIO) * 2 * FEE_SIDE_MXF + tq * 2 * FEE_SIDE + q * tax
    return q * (2 * FEE_SIDE + tax)


def _is_night(t):
    return str(t.get("entry_time") or "") >= "15:00"


def strat_name(t, day_res, night_res):
    """這一筆是誰送的。⇒ (盤別, 名字)。對不到 ⇒ 名字 None（畫面寫「手動」）。"""
    e = _num(t.get("entry"))
    if _is_night(t):
        for r in night_res:
            if _num(r.get("entry")) == e:
                return "夜盤", NIGHT_NAME.get(r.get("method"), r.get("method"))
        return "夜盤", None
    for r in day_res.get(str(t.get("date")), []):
        if _num(r.get("entry")) == e:
            if r.get("method") == "A":
                return "日盤", "快攻回馬槍"
            return "日盤", CAND_NAME.get(r.get("cand"), r.get("cand"))
    return "日盤", None


def _night_label(t):
    """夜盤單算在出場那天，註明是哪一晚（出場在凌晨 ⇒ 前一個日曆日的晚上）。"""
    try:
        d = date.fromisoformat(str(t.get("date")))
    except ValueError:
        return None
    if str(t.get("exit_time") or "") < "15:00":
        d = date.fromordinal(d.toordinal() - 1)
    return "%02d-%02d 晚" % (d.month, d.day)


def build(rows, trades, day_res, night_res, eff_deposit, live=None, today=None):
    """
    ⇒ {"months": {"YYYY-MM": {sum…, "days": [...]}}, "keys": [...]}。
    rows：權益紀錄（照日期排）；trades：{date: [real_trades 列]}；day_res：{date: [autofire result 列]}；
    night_res：[nightfire result 列]；eff_deposit(prev, cur)：goal.eff_deposit；
    live：今天券商現在那一份（跟 rows 同欄位，可為 None）—— 有的話**取代**今天 14:00 那一列（比較新）。
    """
    rs = [r for r in rows if isinstance(r.get("equity"), (int, float))]
    if live and isinstance(live.get("equity"), (int, float)) and today:
        rs = [r for r in rs if str(r.get("date")) != str(today)] + [dict(live, date=str(today))]
    rs.sort(key=lambda r: str(r["date"]))
    # ⭐ 2026-11-18 Benson 問 11-16／11-17 兩張卡的「差 ±41,8xx」：夜盤單在**當晚**（午夜前）就出場（11-16 23:07 停損）⇒
    #   成績單記在 11-16，但券商把夜盤算進**下一個交易日**（11-16 那列是 14:00 抓的、根本還沒有這筆）⇒ 一天多一筆、隔天少一筆。
    #   ⇒ 午夜前出場的夜盤單改記到「日期在它之後的第一列權益」（凌晨出場的本來就記在隔天，不動）。
    rdates = [str(r["date"]) for r in rs]
    book = {}
    for td, lst in trades.items():
        for t in lst:
            bd = str(td)
            if _is_night(t) and str(t.get("exit_time") or "") >= "15:00":
                nx = [x for x in rdates if x > bd]
                if nx:
                    bd = nx[0]
                else:
                    bd = None              # 下一列權益還沒出來 ⇒ 先不列（出來那天就進）
            if bd and bd not in rdates:
                # ⭐ 2026-11-30 週五夜盤凌晨出場 ⇒ 成績單記在週六（沒有權益那一列）⇒ 以前整筆不見、虧損被算進「手續費」。
                #   ⇒ 記到「日期在它之後的第一列權益」（券商也是算進下一個交易日）。
                nx = [x for x in rdates if x > bd]
                bd = nx[0] if nx else None
            if bd:
                book.setdefault(bd, []).append(t)
    days = []
    for i, r in enumerate(rs):
        if i == 0:
            continue                       # 第一列只當起點（那天之前的權益不知道）
        prev = rs[i - 1]
        dep = float(eff_deposit(prev, r) or 0)
        # 權益含未平倉損益 ⇒ 扣掉未平倉的變化（還沒平的部位不是金流；平倉那天才進明細）
        fl = (_num(r.get("float_pl")) or 0.0) - (_num(prev.get("float_pl")) or 0.0)
        net = round(float(r["equity"]) - float(prev["equity"]) - dep - fl)
        d = str(r["date"])
        items = []
        if dep:
            it = {"k": "dep", "amt": round(dep)}
            if not float(r.get("deposit") or 0):
                it["inferred"] = True      # 券商那欄寫 0、是用權益變化推出來的 ⇒ 畫面照實標「推算」
            items.append(it)
        tsum, est = 0, 0
        day_tr = book.get(d, [])
        if r.get("live_at"):
            # ⭐ 10-29：券商那一份是 live_at 那一刻抓的；之後才出場的單還沒進權益 ⇒ 先不列（下一次更新就會進來），
            #    否則會標「對不起來」（10-29 09:14 停損、帳戶是 09:13:58 抓的 ⇒ 誤標 +7,515）
            day_tr = [t for t in day_tr if str(t.get("date")) != d or str(t.get("exit_time") or "") <= str(r["live_at"])]
        for t in sorted(day_tr, key=lambda x: str(x.get("entry_time") or "")):
            if not _is_night(t):
                continue
            items.append(_trade_item(t, day_res, night_res))
            tsum += items[-1]["amt"]
            est += est_fee(t)
        for t in sorted(day_tr, key=lambda x: str(x.get("entry_time") or "")):
            if _is_night(t):
                continue
            items.append(_trade_item(t, day_res, night_res))
            tsum += items[-1]["amt"]
            est += est_fee(t)
        fee = tsum - net                   # 倒推：交易 − 淨額 ＝ 付掉的費稅
        unexp = 0                          # 說不出來的錢（＋＝多出來、−＝不見了）
        if abs(fee - est) > FEE_TOL and not r.get("live_at"):
            # （今天盤中那一份 ⇒ 還沒出場的單會先扣進場費、券商數字也有時間差 ⇒ 不標；14:00 那列寫進去才對帳）
            # 對不起來 ⇒ 費稅照費率估，剩下的照實列成「差多少」（⛔ 不塞進費稅裡吞掉）
            fee = est
            unexp = round(net - (tsum - est))
        if fee:
            items.append({"k": "fee", "amt": -round(fee)})
        if not items and not unexp:
            continue                       # 什麼都沒發生的日子不列
        try:
            wd = WEEK[date.fromisoformat(d).weekday()]
        except ValueError:
            wd = ""
        days.append({"date": d, "wd": wd, "bal": round(float(r["equity"])), "items": items,
                     "dep": round(dep), "trade": round(tsum), "fee": -round(fee),
                     "diff": unexp or None, "start_bal": round(float(prev["equity"])),
                     "start_date": str(prev["date"])})
    months = {}
    for dd in days:
        ym = dd["date"][:7]
        M = months.setdefault(ym, {"dep": 0, "trade": 0, "fee": 0, "diff": 0, "days": []})
        M["dep"] += dd["dep"]
        M["trade"] += dd["trade"]
        M["fee"] += dd["fee"]
        M["diff"] += dd["diff"] or 0
        M["days"].append(dd)
    for ym, M in months.items():
        M["net"] = M["trade"] + M["fee"] + M["diff"]
        M["days"].sort(key=lambda x: x["date"], reverse=True)
    return {"months": months, "keys": sorted(months)}


def _trade_item(t, day_res, night_res):
    sess, name = strat_name(t, day_res, night_res)
    q = int(t.get("qty") or 1)
    pts = _num(t.get("points")) or 0
    return {"k": "trade", "sess": sess, "name": name or "手動",
            "dir": "做多" if t.get("dir") == "long" else ("做空" if t.get("dir") == "short" else ""),
            "pts": round(pts), "qty": q, "amt": round(pts * q * PT_VALUE),
            "entry": _num(t.get("entry")), "entry_time": str(t.get("entry_time") or "")[:8],
            "exit": _num(t.get("exit")), "exit_time": str(t.get("exit_time") or "")[:8],
            "why": WHY.get(t.get("reason"), t.get("reason") or ""), "why_code": t.get("reason") or "",
            "night": _night_label(t) if sess == "夜盤" else None}


def to_phone(out):
    """
    ⭐ 2026-10-21 手機 App 要的形狀（同一份 build() 結果換個樣子，⛔ 不重算）：
    {"months":[{"key","dep","pl","fee","diff","net","start":[MM-DD, 結餘],
                "days":[{"d","w","bal","diff","items":[{k:dep,amt[,inferred]}|{k:trade,…,why(代碼),why_txt,night_of}|{k:fee,amt}]}]}]}
    months 舊到新；days 新到舊。night_of＝夜盤那一晚的 MM-DD（日盤 None）。
    """
    res = []
    for ym in out.get("keys") or []:
        M = out["months"][ym]
        days = M.get("days") or []
        first = min(days, key=lambda x: x["date"]) if days else None
        pd = []
        for d in days:
            items = []
            for x in d["items"]:
                if x["k"] == "trade":
                    nt = x.get("night")
                    items.append({"k": "trade", "sess": x["sess"], "name": x["name"], "dir": x["dir"],
                                  "pts": x["pts"], "qty": x["qty"], "amt": x["amt"],
                                  "entry": x["entry"], "entry_time": x["entry_time"],
                                  "exit": x["exit"], "exit_time": x["exit_time"],
                                  "why": x.get("why_code") or "", "why_txt": x.get("why") or "",
                                  "night_of": nt.split(" ")[0] if nt else None})
                else:
                    items.append(dict(x))
            pd.append({"d": d["date"][5:], "w": d["wd"], "bal": d["bal"], "diff": d["diff"], "items": items})
        res.append({"key": ym, "dep": M["dep"], "pl": M["trade"], "fee": M["fee"], "diff": M["diff"], "net": M["net"],
                    "start": [first["start_date"][5:], first["start_bal"]] if first else None, "days": pd})
    return {"months": res}


# ── 讀檔（面板呼叫；⛔ 任何一份讀壞只少那一份） ──────────────────────

def read_jsonl(p):
    out = []
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def load_trades(trade_dir):
    tr = {}
    for p in sorted(trade_dir.glob("*.jsonl")) if trade_dir.exists() else []:
        for t in read_jsonl(p):
            if t.get("date"):
                tr.setdefault(str(t["date"]), []).append(t)
    return tr


def load_day_res(fire_dir):
    out = {}
    for p in sorted(fire_dir.glob("20*.jsonl")) if fire_dir.exists() else []:
        for r in read_jsonl(p):
            if r.get("rec") == "result" and r.get("ok") and r.get("date"):
                out.setdefault(str(r["date"]), []).append(r)
    return out


def build_from_dir(shioaji_dir, eff_deposit, live=None, today=None):
    """⇒ build() 的結果；直接讀 tools/shioaji 底下那幾份（equity／real_trades／autofire／nightfire）。"""
    from pathlib import Path
    h = Path(shioaji_dir)
    rows = []
    for p in sorted((h / "equity").glob("*.jsonl")) if (h / "equity").exists() else []:
        rows += [r for r in read_jsonl(p) if r.get("date")]
    seen, uniq = set(), []
    for r in sorted(rows, key=lambda r: str(r["date"])):
        if str(r["date"]) not in seen:
            seen.add(str(r["date"]))
            uniq.append(r)
    return build(uniq, load_trades(h / "real_trades"), load_day_res(h / "autofire"),
                 load_night_res(h / "nightfire"), eff_deposit, live=live, today=today)


def load_night_res(nf_dir):
    out = []
    for p in sorted(nf_dir.glob("20*.jsonl")) if nf_dir.exists() else []:
        out += [r for r in read_jsonl(p) if r.get("rec") == "result" and r.get("ok") is not False]
    return out
