# -*- coding: utf-8 -*-
"""
備份大檔切段（2026-12-12，QA 退件：加錄週選後忙的日子五檔 .gz 估約 130 MB，超過 GitHub 單檔 100 MB）離線測試。
⛔ 全在暫存資料夾裡跑：不碰真的 trade-data、不 git、不推。

守的東西：
  ① 超過 CHUNK_OVER 的非 csv ⇒ <檔名>.chunks/part01…（每段 ≤ CHUNK_BYTES）＋_CHUNKS.json；不再列進 SKIPPED
  ② 切開再接回：sha256 一模一樣（含剛好整除、差 1 byte 的邊界）
  ③ 沒變就不重寫；小檔照舊整檔複製
  ④ restore_data：自動接回、驗 sha256；段落壞掉 ⇒ 不寫、本機原檔不動；.chunks 裡的段落不會被當成一般檔還原
"""
import hashlib
import json
import os
import pathlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8")

import backup_data as BD
import restore_data as RD

FAIL = 0


def chk(name, got, want):
    global FAIL
    ok = got == want
    if not ok:
        FAIL += 1
    print(("  ✅ " if ok else "  ❌ ") + name + ("" if ok else "：拿到 %r，要 %r" % (got, want)))


def sha(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


tmp = pathlib.Path(tempfile.mkdtemp(prefix="__tmp__bkchunk_"))
BD.log = lambda m: None
try:
    BD.CHUNK_OVER, BD.CHUNK_BYTES = 1000, 300          # 縮小比例來測（正式：95 MB／90 MB）
    src_dir, dst_dir = tmp / "depth_logs", tmp / "backup" / "depth_logs"
    src_dir.mkdir(parents=True)

    print("\n=== ① ② 切段＋接回 ===")
    for n in (1001, 1200, 1500, 1501):                 # 1200／1500 剛好整除；1001、1501 多 1 byte
        src = src_dir / ("2026-12-%02d.jsonl.gz" % (n % 28 + 1))
        src.write_bytes(os.urandom(n))
        BD.SKIPPED.clear()
        moved = BD.mirror_file(src, dst_dir / src.name)
        cd = dst_dir / (src.name + ".chunks")
        meta = json.loads((cd / "_CHUNKS.json").read_text(encoding="utf-8"))
        parts = [cd / p for p in meta["parts"]]
        want_n = -(-n // 300)
        chk("  %d bytes ⇒ %d 段、每段 ≤ 300" % (n, want_n), (len(parts), max(p.stat().st_size for p in parts) <= 300),
            (want_n, True))
        chk("  %d bytes ⇒ 不在 SKIPPED、沒有整檔放進備份" % n, (BD.SKIPPED, (dst_dir / src.name).exists()), ([], False))
        chk("  %d bytes ⇒ 這次動了 段數＋1（_CHUNKS.json）" % n, moved, want_n + 1)
        joined = b"".join(p.read_bytes() for p in parts)
        chk("  %d bytes ⇒ 接回 sha256 一樣" % n, hashlib.sha256(joined).hexdigest(), sha(src))
        chk("  %d bytes ⇒ _CHUNKS.json 記的 sha256／大小對" % n, (meta["sha256"], meta["size"]), (sha(src), n))
        chk("  %d bytes ⇒ 沒變就不重寫" % n, BD.mirror_file(src, dst_dir / src.name), 0)

    print("\n=== ③ 小檔照舊 ===")
    small = src_dir / "2026-11-30.jsonl.gz"
    small.write_bytes(os.urandom(999))
    chk("  ≤ CHUNK_OVER ⇒ 整檔複製", (BD.mirror_file(small, dst_dir / small.name), (dst_dir / small.name).exists(),
                                    (dst_dir / (small.name + ".chunks")).exists()), (1, True, False))
    chk("  正式門檻：超過 95 MB 才切、每段 90 MB（< GitHub 100 MB）",
        ("CHUNK_OVER = 95e6" in (HERE / "backup_data.py").read_text(encoding="utf-8"),
         "CHUNK_BYTES = 90 * 1000 * 1000" in (HERE / "backup_data.py").read_text(encoding="utf-8")), (True, True))

    print("\n=== ④ 還原 ===")
    src = src_dir / "2026-12-12.jsonl.gz"
    src.write_bytes(os.urandom(2345))
    BD.mirror_file(src, dst_dir / src.name)
    cd = dst_dir / (src.name + ".chunks")
    out = tmp / "restored" / src.name
    print("   ", RD.join_chunks(cd, out, dry=False, force=False))
    chk("  join_chunks 接回 sha256 一樣", sha(out), sha(src))
    chk("  已存在 ⇒ 不蓋", RD.join_chunks(cd, out, dry=False, force=False).startswith("已存在"), True)
    keep = out.read_bytes()
    (cd / "part02").write_bytes(b"x" * 300)            # 段落壞掉
    r = RD.join_chunks(cd, out, dry=False, force=True)
    chk("  ⛔ 段落壞掉 ⇒ 不寫、本機原檔不動、沒留暫存檔",
        (r.startswith("⛔"), out.read_bytes() == keep, (out.parent / (out.name + ".restoring")).exists()),
        (True, True, False))
    BD.mirror_file(src, dst_dir / src.name)            # 修回來（mtime 沒變但段落內容不同 ⇒ 下面重寫一次）
    (cd / "_CHUNKS.json").unlink()
    BD.mirror_file(src, dst_dir / src.name)
    # 走 restore_data.main() 整套：.chunks 接回、裡面的段落不會被當成一般檔還原
    RD.SRC = tmp / "backup"
    restore_root = tmp / "restore_root"
    RD.MAP = [(tmp / "backup", restore_root)]
    old_argv = sys.argv
    sys.argv = ["restore_data.py"]
    try:
        RD.main()
    finally:
        sys.argv = old_argv
    got = restore_root / "depth_logs" / src.name
    chk("  main()：.chunks 接回原檔名、sha256 一樣", got.exists() and sha(got) == sha(src), True)
    chk("  main()：段落與 _CHUNKS.json 沒被當成一般檔還原",
        [p.name for p in (restore_root / "depth_logs").rglob("*") if p.name.startswith(("part", "_CHUNKS"))], [])
    chk("  main()：小檔照舊還原", (restore_root / "depth_logs" / small.name).exists(), True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n" + ("全部通過" if not FAIL else "❌ %d 項失敗" % FAIL))
sys.exit(1 if FAIL else 0)
