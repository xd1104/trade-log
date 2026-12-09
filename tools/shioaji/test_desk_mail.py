# -*- coding: utf-8 -*-
"""
【研究部週報】desk_mail.py 的探針 —— 離線、全部在暫存資料夾、⛔ 不碰真的 analyst/。
在守的事：
  ① 檢查：空內容／太長／週次格式錯／關卡不認得／欄位打錯 ⇒ 擋；⛔ 不套用分析師的禁用字眼（研究會寫勝率、期望值）
  ② 發佈：id ＝ desk-<ISO 週>、關卡文字後端組好、同一週重發 ⇒ 覆蓋＋變回未讀
  ③ 同一個信件匣：列表兩種信都有、各自標 kind、未讀合計；分析師舊資料照讀
  ④ 讀過同步：面板讀過、手機 data/analyst-read.json 帶 desk- 前綴併得進來；兩種信同一週不互蓋；舊格式（沒前綴）照收
  ⑤ 手機全文包帶到研究部那封
  ⑥ 真的 analyst/ 沒被碰
用法：python test_desk_mail.py
"""
import json
import pathlib
import shutil
import sys
import tempfile
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyst as A  # noqa: E402
import desk_mail as D  # noqa: E402

FAILS = []


def chk(name, got, want):
    ok = got == want
    print(("  OK     " if ok else "  FAIL   ") + name + ("" if ok else "  (得到 %r，期待 %r)" % (got, want)))
    if not ok:
        FAILS.append(name)


def good():
    return {"week": "2026-W50", "title": "研究部第 1 週（2026-12-12）",
            "push": "本週推進：1 個題目過關、0 個結案",
            "items": [{"topic": "投信轉倉跨月價差", "dir": "②", "from": 1, "to": 2,
                       "result": "勝率 54%、期望值每筆 +6 點，過寬標準"},
                      {"topic": "滑價降下來", "dir": "⑤", "from": 0, "to": "x", "result": "量不到差別，結案"}],
            "decide": ["要不要去問券商組合單保證金"],
            "next": "D001 可行性三問",
            "board": {"active": 1, "sim": 4, "real": 0, "closed": 2}}


def has(errs, word):
    return any(word in e for e in errs)


REAL_READ, REAL_REPORTS = A.READ_FILE, A.REPORTS_DIR      # ⛔ 先記下真的路徑（下面 sandbox 之後就導走了）
REAL_SNAP = REAL_READ.read_bytes() if REAL_READ.exists() else None
import testkit  # noqa: E402
testkit.sandbox()                    # ⛔ ⑤b 會叫 monitor_push.snapshot：所有寫檔常數先導到暫存區
TMP = pathlib.Path(tempfile.mkdtemp(prefix="__tmp__desk-"))
RD, RF = TMP / "reports", TMP / "read.json"
A.READ_FILE = RF                     # ⛔ 保險：就算哪裡忘了帶 read_file，也只寫暫存區
try:
    print("── ① 檢查")
    chk("好的那份通過", D.validate(good()), [])
    chk("⛔ 不套用分析師禁字：寫勝率／期望值照樣過", D.validate(good()), [])
    chk("（對照）同一句放進分析師會被擋", bool([1 for rx, _w in A.BANNED if rx.search(good()["items"][0]["result"])]), True)
    r = good(); r["title"] = "  "
    chk("標題空白 ⇒ 擋", has(D.validate(r), "title 是空的"), True)
    r = good(); r["items"] = []
    chk("沒有題目 ⇒ 擋", has(D.validate(r), "items 至少"), True)
    r = good(); r["next"] = ""
    chk("下週要做空 ⇒ 擋", has(D.validate(r), "next 是空的"), True)
    r = good(); r["items"][0]["result"] = "字" * 81
    chk("一句結果超過 80 字 ⇒ 擋", has(D.validate(r), "太長"), True)
    r = good(); r["items"] = [dict(good()["items"][0]) for _ in range(7)]
    chk("題目 7 個 ⇒ 擋", has(D.validate(r), "最多 6"), True)
    r = good(); r["decide"] = ["字" * 90] * 3; r["items"] = [dict(topic="字" * 30, result="字" * 80, **{"from": 1, "to": 1})] * 6
    chk("整份加起來太長 ⇒ 擋", has(D.validate(r), "整份太長"), True)
    for wk in ("2026-50", "2026-W5", "2026-W54", "2021-W53", "abc"):
        r = good(); r["week"] = wk
        chk("週次「%s」⇒ 擋" % wk, has(D.validate(r), "week 格式"), True)
    r = good(); r["week"] = "2026-W53"
    chk("2026 有第 53 週 ⇒ 過", D.validate(r), [])
    r = good(); r["items"][0]["to"] = 5
    chk("關卡 5 ⇒ 擋", has(D.validate(r), "0～4"), True)
    r = good(); r["items"][0]["from"] = True
    chk("關卡 True（布林）⇒ 擋", has(D.validate(r), "0～4"), True)
    r = good(); r["decision"] = ["打錯欄位名"]
    chk("欄位打錯（decision）⇒ 擋，不靜靜丟掉", has(D.validate(r), "不認得的欄位"), True)
    r = good(); r["board"]["sim"] = -1
    chk("進度板負數 ⇒ 擋", has(D.validate(r), "board.sim"), True)
    r = good(); del r["board"]["real"]
    chk("進度板少一格 ⇒ 擋", has(D.validate(r), "board.real"), True)
    r = good(); r["decide"] = []
    chk("要你決定可以空", D.validate(r), [])
    r = good(); del r["decide"]
    chk("要你決定可以不寫", D.validate(r), [])
    chk("不是物件 ⇒ 擋", bool(D.validate([1, 2])), True)

    print("── ② 發佈")
    ok, p = D.publish(good(), reports_dir=RD)
    chk("發佈成功", ok, True)
    chk("檔名＝desk-<週>.json", pathlib.Path(p).name, "desk-2026-W50.json")
    R = A.load("desk-2026-W50", RD)
    chk("load 讀得到", bool(R), True)
    chk("kind＝desk", R["kind"], "desk")
    chk("關卡文字後端組好", (R["items"][0]["from_word"], R["items"][0]["to_word"], R["items"][1]["to_word"]),
        ("第 1 關 現象", "第 2 關 回測", "結案"))
    chk("週一～週五", R["range"], "12/07～12/11")
    ok, errs = D.publish(dict(good(), title=""), reports_dir=RD)
    chk("檢查沒過 ⇒ 不發佈", ok, False)
    r = good(); del r["week"]
    ok, p2 = D.publish(r, reports_dir=TMP / "r2", today=date(2026, 12, 12))
    chk("沒寫 week ⇒ 用今天所在的週", pathlib.Path(p2).name, "desk-2026-W50.json")

    print("── ③ 同一個信件匣")
    facts = {"id": "2026-W50", "range": "12/07～12/11"}
    ai = {"verdict": {"lamp": "ok", "line": "一切正常。"},
          "news": [{"date": "12/10", "tag": "data", "title": "t", "summary": "s",
                    "sources": [{"title": "x", "url": "https://example.com/a"}]}]}
    chk("分析師同一週照樣發得出去", A.publish(facts, ai, reports_dir=RD)[0], True)
    (RD / "2026-W49.json").write_text(json.dumps({"id": "2026-W49", "made_at": "2026-12-05T09:00:00",
                                                  "verdict": {"lamp": "wn", "line": "舊的"}}), encoding="utf-8")
    it = A.index(RD, RF)
    chk("列表三封（研究部 1＋分析師 2）", [x["id"] for x in it], ["desk-2026-W50", "2026-W50", "2026-W49"])
    chk("各自標 kind", [x["kind"] for x in it], ["desk", "analyst", "analyst"])
    chk("研究部那封：一句＝本週推進、要你決定 1 件", (it[0]["line"], it[0]["n_decide"], it[0]["lamp"]),
        ("本週推進：1 個題目過關、0 個結案", 1, None))
    chk("分析師舊資料照讀（燈號、一句）", (it[2]["lamp"], it[2]["line"], it[2]["title"]), ("wn", "舊的", "2026 第 49 週"))
    chk("未讀合計 3", sum(1 for x in it if not x["read"]), 3)
    for i in range(14):
        (RD / ("desk-2025-W%02d.json" % (i + 1))).write_text(json.dumps({"made_at": "2025-01-01T00:00:00"}), encoding="utf-8")
    it = A.index(RD, RF)
    chk("各自最多 12 封（研究部塞 15 封，分析師 2 封照樣在）",
        (sum(1 for x in it if x["kind"] == "desk"), sum(1 for x in it if x["kind"] == "analyst")), (12, 2))
    for f in RD.glob("desk-2025-*.json"):
        f.unlink()
    chk("亂取名的檔不進列表", (RD / "desk-xx.json").write_text("{}", encoding="utf-8") and
        "desk-xx" in [x["id"] for x in A.index(RD, RF)], False)
    (RD / "desk-xx.json").unlink()

    print("── ④ 讀過同步")
    chk("面板讀過研究部 ⇒ True", A.mark_read("desk-2026-W50", "pc", RF), True)
    it = {x["id"]: x["read"] for x in A.index(RD, RF)}
    chk("⛔ 只有研究部那封變讀過（分析師同一週不受影響）", (it["desk-2026-W50"], it["2026-W50"]), (True, False))
    chk("亂寫的 id 不收", A.mark_read("desk-亂寫", "pc", RF), False)
    # 同一週重發 ⇒ 覆蓋、變回未讀
    r = A.load("desk-2026-W50", RD); r["made_at"] = "2099-01-01T00:00:00"
    (RD / "desk-2026-W50.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    chk("同一週重發（產生時間變新）⇒ 變回未讀", {x["id"]: x["read"] for x in A.index(RD, RF)}["desk-2026-W50"], False)
    import time
    RD2, RF2 = TMP / "rp", TMP / "rp.json"          # 另一組，不受上面手寫 2099 的影響
    D.publish(good(), reports_dir=RD2)
    A.mark_read("desk-2026-W50", "pc", RF2)
    chk("真的發一次 → 讀過", A.index(RD2, RF2)[0]["read"], True)
    time.sleep(1.1)
    D.publish(good(), reports_dir=RD2)
    chk("⛔ 真的重發（publish 本身、內容一樣）⇒ 變回未讀", A.index(RD2, RF2)[0]["read"], False)
    ok, _p = D.publish(dict(good(), push="本週推進：改過"), reports_dir=RD)
    chk("真的重發一次 ⇒ 覆蓋（同一個檔、內容換新）", (A.load("desk-2026-W50", RD)["push"], len(list(RD.glob("desk-*.json")))),
        ("本週推進：改過", 1))
    # 手機：同一份 data/analyst-read.json，兩種鍵並存；舊格式只有分析師的鍵
    n = A.merge_phone({"read": {"desk-2026-W50": "2099-01-02T08:00:00", "2026-W49": "2099-01-02T08:00:00",
                                "desk-亂寫": "2099-01-02T08:00:00", "desk-2026-W51": 5}}, read_file=RF)
    chk("手機兩種信都併進來（壞的跳過）", n, 2)
    it = {x["id"]: x["read"] for x in A.index(RD, RF)}
    chk("手機讀過 ⇒ 研究部、分析師 W49 都讀過；分析師 W50 還是未讀",
        (it["desk-2026-W50"], it["2026-W49"], it["2026-W50"]), (True, True, False))
    A.mark_read("2026-W50", "pc", RF, at="2099-01-03T09:00:00")
    m = A.read_map(RF)
    chk("讀過狀態裡兩種鍵各自一筆、不互蓋",
        (m["desk-2026-W50"]["at"], m["2026-W50"]["at"]), ("2099-01-02T08:00:00", "2099-01-03T09:00:00"))
    chk("via 記成 phone", m["desk-2026-W50"]["via"], "phone")

    print("── ⑤ 手機全文包")
    b = A.bundle(RD)
    chk("全文包帶到研究部那封", [x.get("id") for x in b["reports"] if x.get("kind") == "desk"], ["desk-2026-W50"])
    ok, _p = D.publish(dict(good(), next="換一句"), reports_dir=RD)
    chk("重發 ⇒ 指紋變了（手機會重抓）", A.bundle(RD)["hash"] != b["hash"], True)

    print("── ⑤b 手機快照的列表帶得到 kind／title（monitor_push 只挑白名單欄位）")
    import monitor_push as MP
    _g = MP._get
    _ix = A.index(RD, RF)
    MP._get = lambda port, path: ({"ok": True, "items": _ix, "unread": 0, "hash": "h"}
                                  if path.startswith("/api/analyst/index") else {})
    try:
        sa = (MP.snapshot(1) or {}).get("analyst") or {}
    finally:
        MP._get = _g
    dk = [x for x in sa.get("items") or [] if x.get("id") == "desk-2026-W50"]
    chk("快照裡研究部那封帶 kind／title／n_decide",
        dk and (dk[0].get("kind"), dk[0].get("title"), dk[0].get("n_decide")), ("desk", "研究部第 1 週（2026-12-12）", 1))

    print("── ⑥ 指令列")
    f_ok = TMP / "__tmp__ok.json"
    f_ok.write_text(json.dumps(good(), ensure_ascii=False), encoding="utf-8")
    f_bad = TMP / "__tmp__bad.json"
    f_bad.write_text(json.dumps(dict(good(), push=""), ensure_ascii=False), encoding="utf-8")
    chk("check 好的 ⇒ 0", D.main(["check", str(f_ok)]), 0)
    chk("check 壞的 ⇒ 1", D.main(["check", str(f_bad)]), 1)
    chk("沒給檔 ⇒ 2", D.main(["publish"]), 2)
    _old = A.REPORTS_DIR
    A.REPORTS_DIR = TMP / "cli"
    try:
        chk("publish ⇒ 0、寫進（導過的）REPORTS_DIR", (D.main(["publish", str(f_ok)]),
                                                     (TMP / "cli" / "desk-2026-W50.json").exists()), (0, True))
    finally:
        A.REPORTS_DIR = _old

    print("── ⑦ 真的 analyst/ 沒被碰")
    chk("真的 read.json 沒變", (REAL_READ.read_bytes() if REAL_READ.exists() else None) == REAL_SNAP, True)
    chk("真的 reports/ 沒有測試週報", (REAL_REPORTS / "desk-2026-W50.json").exists() and
        "研究部第 1 週（2026-12-12）" in (REAL_REPORTS / "desk-2026-W50.json").read_text(encoding="utf-8"), False)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("全部通過 ✅" if not FAILS else "⛔ %d 項失敗" % len(FAILS))
sys.exit(1 if FAILS else 0)
