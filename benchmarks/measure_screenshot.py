"""screenshot 延迟复测：分段计时 + 对照 snapshot + 记录输出尺寸。

交接单 P2：screenshot median 由 783.8 ms 回退到 2003.8 ms（p95 2004.4，n=5）。
p95 与 median 几乎相同，指向固定开销而非抖动，故同时记录：
  - 单次墙钟耗时
  - 产出 PNG 的像素尺寸与字节数
  - 同轮 snapshot 耗时做对照
"""

from __future__ import annotations

import json
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from drivers.bsk import BskDriver  # noqa: E402
from protocol import Action  # noqa: E402

BSK = r"D:\Agent\bsk\bsk.exe"
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 5
OUT = Path(__file__).resolve().parent / "results" / "screenshot"


def png_size(path: str) -> tuple[int, int]:
    """读 PNG IHDR 取宽高。"""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return (0, 0)
        w, h = struct.unpack(">II", head[16:24])
        return (w, h)
    except Exception:
        return (0, 0)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=60)

    d = BskDriver(tmp_dir=str(OUT), window_mode="own")
    d._keep_session = True
    shots, snaps = [], []
    try:
        d.execute(Action(type="navigate", target="https://mimo.mi.com/"))
        time.sleep(1)

        for i in range(ROUNDS):
            p = str(OUT / f"shot-{i}.png")
            t0 = time.perf_counter()
            d.execute(Action(type="screenshot", artifact=p))
            dt = (time.perf_counter() - t0) * 1000
            w, h = png_size(p)
            size = Path(p).stat().st_size if Path(p).exists() else 0
            shots.append(dt)
            print(f"  screenshot#{i+1}: {dt:7.1f} ms  {w}x{h}  {size/1024:.0f} KB")

            t0 = time.perf_counter()
            d.execute(Action(type="snapshot"))
            st = (time.perf_counter() - t0) * 1000
            snaps.append(st)
            print(f"  snapshot  #{i+1}: {st:7.1f} ms")
    finally:
        try:
            d.close()
        except Exception:
            pass
        subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=60)

    def stat(name, xs):
        if not xs:
            return
        print(f"{name}: median={statistics.median(xs):.1f} ms  "
              f"min={min(xs):.1f}  max={max(xs):.1f}  "
              f"stdev={statistics.stdev(xs) if len(xs) > 1 else 0:.1f}")

    print("\n=== 汇总 ===")
    stat("screenshot", shots)
    stat("snapshot  ", snaps)
    if shots and snaps:
        ratio = statistics.median(shots) / statistics.median(snaps)
        print(f"screenshot / snapshot = {ratio:.2f}x")
    (OUT / "measure.json").write_text(
        json.dumps({"screenshot_ms": shots, "snapshot_ms": snaps}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
