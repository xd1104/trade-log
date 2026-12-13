# -*- coding: utf-8 -*-
"""
【資料備份】研究資料＋面板本機資料 ⇒ 私人 GitHub repo `xd1104/trade-data`（2026-09-26 Benson 交辦）。

為什麼：程式碼在 GitHub，但策略要用的歷史（快攻 40 天、開箱 20 天、夜盤 40 晚）、真單紀錄、模擬紀錄、
逐筆行情、整個 tick-research 都只在這台電腦 —— 電腦壞了，策略會因為「歷史不夠」停擺、真單紀錄也沒了。

怎麼跑：面板每天 05:30（夜盤 04:58 已平、日盤 08:45 才開 ⇒ 一定沒有部位、網路空著）**另開這支**、最低優先權、
⛔ 面板自己不做上傳（停損每秒看 4 次報價，不可以被幾百 MB 的上傳拖住）。也可以手動跑：
    .venv\\Scripts\\python.exe tools\\shioaji\\backup_data.py
結果寫在 `backup/status.json`（面板【帳戶】與手機監控讀它）。

⛔⛔ **白名單**：只備份下面列出來的東西。金鑰（.env、*.pfx、MONITOR_KEY.json、VAPID_PRIVATE.txt）、
   開關檔（AUTO_ORDERS_ON、NIGHT_ORDERS_ON、REAL_ORDERS_ON、RISK_OVERRIDE）、記錄檔一律不碰；
   上傳前再掃一次檔名與內容（`_secret_hits()`），有一個可疑就整批不推。
⭐ 超過 95 MB 的非 csv（五檔 .gz）照位元組切段（`*.chunks/`，2026-12-12）。
⭐ 大 csv（> SPLIT_MB）切成「每月一檔」再放（GitHub 單檔上限 100 MB；整份每天改寫會讓 repo 越來越肥）。
   還原：`restore_data.py` 會把每月的檔接回原本那一個。
⛔ 只新增／覆蓋，**不刪**（本機刪掉的檔，備份裡照留 —— 備份就是要防手滑）。
"""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = Path(__file__).resolve().parent                       # trade-log/tools/shioaji
ROOT = HERE.parent.parent.parent                             # Desktop/claude
DEST = ROOT / "trade-data"                                   # 私人 repo 的本機工作目錄
REMOTE = "https://github.com/xd1104/trade-data.git"
STATUS = HERE / "backup" / "status.json"                     # ⛔ gitignore
LOCK = HERE / "backup" / "running.lock"
SPLIT_MB = 20
# ⭐ 2026-12-12（QA 退件：加錄週選後忙的日子五檔 .gz 估約 130 MB）：GitHub 單檔上限 100 MB ⇒
#    超過 CHUNK_OVER 的非 csv **照位元組切段**放進 `<檔名>.chunks/part01、part02…`（各 ≤ CHUNK_BYTES）＋`_CHUNKS.json`
#    （原檔大小、sha256、段落順序）。還原：restore_data.py 依序接回並驗 sha256；手動也行（看 _CHUNKS.json 的 how）。
CHUNK_OVER = 95e6
CHUNK_BYTES = 90 * 1000 * 1000
PUSH_BATCH_MB = 700                                          # 一次 push 別太大（GitHub 單次上限 2 GB）

# ── 白名單 ────────────────────────────────────────────────────────────
PANEL_ITEMS = [   # trade-log/tools/shioaji 底下、只在本機的資料（程式碼本身在 trade-log repo）
    "sim_lanes", "fast_hist.jsonl", "orb_hist.jsonl", "trend_ctx.json", "tsm_ctx.json", "usml_ctx.json",
    "real_trades", "real_orders", "autofire", "nightfire", "equity", "analyst", "riskcap", "usage",
    "tick_hist", "tick_logs", "tmf_1min.csv", "txf_1min.csv", "index_1min.csv", "intraday.csv",
    "us_bars", "us_spy", "stats.json", "calibration.json", "my_trades.json", "practice_trades",
    "replay_log", "daily_reports", "morning_logs", "autotest", "sim_orders", "review_cache.json",
    # ⭐ 2026-10-14 多口：目前在第幾級／試車進度（LOTS_LEVEL.json）與口數紀錄（lots/）——
    #    電腦重灌少了它會退回 1＋1、試車通過也要重跑（QA 10-14 建議）
    "LOTS_LEVEL.json", "lots",
]
PANEL_SKIP_DIRS = {"cache", "__pycache__"}
RESEARCH = ROOT / "tick-research"
RESEARCH_SKIP_DIRS = {"__pycache__", ".git"}
RESEARCH_SKIP_EXT = {".log", ".pyc"}
# ⛔ 不管在哪裡、長什麼名字，這些一律不備份
SECRET_NAME = re.compile(r"(^\.env|\.pfx$|\.p12$|\.pem$|token|secret|MONITOR_KEY|VAPID_PRIVATE|password|"
                         r"^AUTO_ORDERS_ON|^NIGHT_ORDERS_ON|^REAL_ORDERS_ON|^RISK_OVERRIDE)", re.I)
SECRET_TEXT = re.compile(rb"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
                         rb"SHIOAJI_SECRET_KEY\s*=\s*\S{8,}|SHIOAJI_API_KEY\s*=\s*\S{8,})")


def log(msg):
    print("[備份] " + msg, flush=True)


def _sha(b):
    return hashlib.sha1(b).hexdigest()


def _same(src, dst):
    try:
        s, d = src.stat(), dst.stat()
    except FileNotFoundError:
        return False
    if s.st_size != d.st_size:
        return False
    if abs(s.st_mtime - d.st_mtime) < 2:
        return True
    return _sha(src.read_bytes()) == _sha(dst.read_bytes())


def _month_key(first):
    first = first.strip()
    if re.fullmatch(r"\d{12,}", first):                       # epoch 毫秒／奈秒
        v = int(first)
        v = v / 1e9 if v > 1e15 else v / 1e3
        return datetime.fromtimestamp(v, tz=timezone.utc).strftime("%Y-%m")
    m = re.match(r"(\d{4})-(\d{2})", first) or re.fullmatch(r"(\d{4})(\d{2})\d{2}", first)   # ⭐ 12-02：20200803 這種也認
    return "%s-%s" % (m.group(1), m.group(2)) if m else "other"


def split_csv(src, dst_dir):
    """大 csv ⇒ dst_dir/YYYY-MM.csv（每檔都帶表頭）。⇒ 這次改了幾個月份檔。"""
    parts = {}
    with open(src, encoding="utf-8", newline="") as f:
        rd = csv.reader(f)
        head = next(rd, None)
        if head is None:
            return 0
        for row in rd:
            if not row:
                continue
            parts.setdefault(_month_key(row[0]), []).append(row)
    datas = {}
    for k, rows in parts.items():
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(head)
        w.writerows(rows)
        datas[k] = buf.getvalue().encode("utf-8")
    big = [k for k, d in datas.items() if len(d) > 95e6]
    if big:
        # ⭐ 2026-12-02：twse_5s_full.csv 日期是 20200803 認不出 ⇒ 全進 other.csv 155 MB ⇒ GitHub 拒收、整批備份失敗。
        #    切完還是有一份 > 95 MB ⇒ 這個檔跳過＋警告，別拖垮其他檔。
        log("⚠️ 切月後還有超過 95 MB 的部分（%s），跳過：%s" % (",".join(big), src))
        SKIPPED.append(src.name)
        return 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    for old in dst_dir.glob("*.csv"):          # 月份分法變了 ⇒ 舊的分塊（例如 other.csv）拿掉
        if old.stem not in datas:
            old.unlink()
    changed = 0
    for k, data in datas.items():
        p = dst_dir / (k + ".csv")
        if p.exists() and p.read_bytes() == data:
            continue
        p.write_bytes(data)
        changed += 1
    (dst_dir / "_SPLIT.json").write_text(json.dumps({"source": src.name, "header": head, "months": sorted(parts)},
                                                    ensure_ascii=False), encoding="utf-8")
    return changed


SKIPPED = []      # ⭐ 2026-11-05 健檢：這一輪因為太大沒備份到的檔 ⇒ 寫進 status.json，面板／手機會警告


def mirror_file(src, dst):
    """⇒ 這次動了幾個檔。大 csv 走 split_csv。"""
    if SECRET_NAME.search(src.name):
        return 0
    if src.suffix.lower() == ".csv" and src.stat().st_size > SPLIT_MB * 1e6:
        return split_csv(src, dst.with_name(dst.name + ".parts"))
    if src.stat().st_size > CHUNK_OVER:
        return chunk_file(src, dst.with_name(dst.name + ".chunks"))
    if _same(src, dst):
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return 1


def chunk_file(src, dst_dir):
    """
    ⭐ 2026-12-12 超過 CHUNK_OVER 的非 csv ⇒ dst_dir/part01…（各 ≤ CHUNK_BYTES）＋_CHUNKS.json。⇒ 這次動了幾個檔。
    ⛔ 只新增／覆蓋，不刪（原檔變短時多出來的舊段落留著；還原只照 _CHUNKS.json 的 parts 接，不會接到它）。
    原檔大小與修改時間都沒變、段落也都在 ⇒ 不重讀（壓好的 .gz 不會再變，每天只是確認一下）。
    """
    st = src.stat()
    meta_p = dst_dir / "_CHUNKS.json"
    try:
        old = json.loads(meta_p.read_text(encoding="utf-8"))
        if (old.get("size") == st.st_size and old.get("mtime") == int(st.st_mtime)
                and all((dst_dir / n).exists() for n in old.get("parts", []))):
            return 0
    except (OSError, ValueError):
        pass
    dst_dir.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    names, changed = [], 0
    with open(src, "rb") as f:
        while True:
            b = f.read(CHUNK_BYTES)
            if not b:
                break
            h.update(b)
            name = "part%02d" % (len(names) + 1)
            names.append(name)
            p = dst_dir / name
            if p.exists() and p.stat().st_size == len(b) and p.read_bytes() == b:
                continue
            p.write_bytes(b)
            changed += 1
    meta = {"source": src.name, "size": st.st_size, "mtime": int(st.st_mtime), "sha256": h.hexdigest(),
            "chunk_bytes": CHUNK_BYTES, "parts": names,
            "how": "照 parts 的順序把各段位元組直接接起來＝原檔（restore_data.py 會自動接並驗 sha256；"
                   "手動：Git Bash `cat part01 part02 > 原檔名`、PowerShell 用 cmd /c copy /b part01+part02 原檔名）"}
    txt = json.dumps(meta, ensure_ascii=False, indent=1)
    if not meta_p.exists() or meta_p.read_text(encoding="utf-8") != txt:
        meta_p.write_text(txt, encoding="utf-8")
        changed += 1
    log("大檔切段：%s ⇒ %d 段" % (src.name, len(names)))
    return changed


def mirror_tree(src_dir, dst_dir, skip_dirs, skip_ext=()):
    n = 0
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        for fn in files:
            p = Path(root) / fn
            if p.suffix.lower() in skip_ext:
                continue
            n += mirror_file(p, dst_dir / p.relative_to(src_dir))
    return n


def collect():
    n = 0
    for item in PANEL_ITEMS:
        p = HERE / item
        if not p.exists():
            continue
        if p.is_dir():
            n += mirror_tree(p, DEST / "panel" / item, PANEL_SKIP_DIRS)
        else:
            n += mirror_file(p, DEST / "panel" / item)
    # ⭐ 研究用全天五檔：只帶**壓好的 .gz**（寫完的那幾天）；還在寫的 .jsonl 不帶（一天會長很大、隔天就壓好了）
    dl = HERE / "depth_logs"
    if dl.exists():
        n += mirror_tree(dl, DEST / "panel" / "depth_logs", PANEL_SKIP_DIRS, skip_ext={".jsonl", ".tmp"})
    if RESEARCH.exists():
        n += mirror_tree(RESEARCH, DEST / "research", RESEARCH_SKIP_DIRS, RESEARCH_SKIP_EXT)
    return n


def git(*args, check=True, timeout=3600):
    r = subprocess.run(["git"] + list(args), cwd=str(DEST), capture_output=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError("git %s：%s" % (args[0], (r.stderr or b"").decode("utf-8", "replace")[-300:]))
    return r.stdout.decode("utf-8", "replace")


def ensure_repo():
    if not (DEST / ".git").exists():
        DEST.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "-b", "main")
        git("remote", "add", "origin", REMOTE)
        (DEST / ".gitattributes").write_text("* -text\n", encoding="utf-8")   # ⛔ 不轉換換行（資料要一模一樣）


def _secret_hits(paths):
    hits = []
    for rel in paths:
        p = DEST / rel
        if SECRET_NAME.search(p.name):
            hits.append(rel + "（檔名）")
            continue
        try:
            if p.stat().st_size < 5e6 and p.suffix.lower() in (".json", ".jsonl", ".txt", ".md", ".py", ".csv", ".env", ""):
                if SECRET_TEXT.search(p.read_bytes()):
                    hits.append(rel + "（內容）")
        except OSError:
            pass
    return hits


def commit_and_push():
    """分批 add／commit／push（每批 ≤ PUSH_BATCH_MB）。⇒ (推了幾批, 幾個檔)。"""
    # ⭐ 2026-12-13：中文檔名（2026-W51-v1-退回.json）在一般 status 會被寫成八進位跳脫字 ⇒ git add 找不到、整批備份失敗。
    #   改用 -z（不加引號、不轉碼，NUL 分隔）。
    out = git("status", "--porcelain", "-z", "-uall")
    todo = [ent[3:] for ent in out.split("\0") if len(ent) > 3]
    if not todo:
        return 0, 0
    hits = _secret_hits(todo)
    if hits:
        raise RuntimeError("⛔ 疑似機密，整批不推：" + "、".join(hits[:5]))
    batches, cur, size = [], [], 0.0
    for rel in sorted(todo):
        s = (DEST / rel).stat().st_size if (DEST / rel).exists() else 0
        if cur and size + s > PUSH_BATCH_MB * 1e6:
            batches.append(cur); cur, size = [], 0.0
        cur.append(rel); size += s
    if cur:
        batches.append(cur)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    for i, b in enumerate(batches, 1):
        for j in range(0, len(b), 200):
            git("add", "--", *b[j:j + 200])
        git("commit", "-q", "-m", "備份 %s（%d/%d，%d 個檔）" % (stamp, i, len(batches), len(b)))
        git("push", "-q", "origin", "main")
        log("推上第 %d/%d 批（%d 個檔）" % (i, len(batches), len(b)))
    return len(batches), len(todo)


def write_status(**kw):
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    try:
        old = json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception:
        pass
    st = dict(old, **kw)
    STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 6 * 3600:
        log("上一次還在跑（或 6 小時內中斷過），這次不跑")
        return 0
    LOCK.write_text(str(os.getpid()))
    t0 = time.time()
    write_status(started=datetime.now().isoformat(timespec="seconds"), running=True)
    try:
        ensure_repo()
        n = collect()
        b, files = commit_and_push()
        write_status(running=False, ok=True, at=datetime.now().isoformat(timespec="seconds"), err=None,
                     changed=n, pushed_files=files, batches=b, secs=round(time.time() - t0),
                     skipped=SKIPPED[:20], n_skipped=len(SKIPPED))
        log("完成：本機有變動 %d 個、推上 %d 個檔（%d 批），花 %d 秒" % (n, files, b, time.time() - t0))
        return 0
    except Exception as e:
        write_status(running=False, ok=False, at=datetime.now().isoformat(timespec="seconds"), err=str(e)[:300])
        log("⛔ 失敗：%s" % str(e)[:300])
        return 1
    finally:
        try:
            LOCK.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
