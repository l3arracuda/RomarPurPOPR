"""จุดเริ่มของเว็บแอป

    python -m app                                   เปิดเซิร์ฟเวอร์
    python -m app report r1 --from 2026-11-01 --to 2026-11-30
    python -m app report r2 --supplier S-38-0001
    python -m app report r3 --from 2026-11-01 --to 2026-11-30

สำคัญ: ต้อง import etl.config ก่อนอ่าน os.getenv เพราะโมดูลนั้นเป็นตัวโหลด .env
ถ้าไม่ import ค่า APP_HOST และ APP_PORT ใน .env จะไม่มีผล แล้วแอปจะกลับไปใช้
ค่าเริ่มต้น 127.0.0.1 ซึ่งเครื่องอื่นในวงแลนเข้าไม่ได้

คำสั่ง report อยู่ที่นี่ไม่ใช่ที่ etl เพราะต้องใช้ตัวกรองชุดเดียวกับหน้าเว็บ
"""
import argparse
import datetime as dt
import os
import sys

import uvicorn

from etl import config  # noqa: F401  โหลด .env ตั้งแต่ตอน import


def _report(argv: list[str]) -> int:
    from . import export

    ap = argparse.ArgumentParser(prog="python -m app report")
    ap.add_argument("which", choices=["r1", "r2", "r3"],
                    help="r1=ใบรับเข้า  r2=ค้างรับ  r3=ใบสั่งซื้อ")
    ap.add_argument("--from", dest="dfrom", default="")
    ap.add_argument("--to", dest="dto", default="")
    ap.add_argument("--supplier", default="")
    ap.add_argument("--buyer", default="")
    ap.add_argument("--q", default="")
    ap.add_argument("--kind", default="ใบสั่งซื้อ")
    ap.add_argument("--basis", default="ship", help="r2: ship=กำหนดส่ง po=วันที่ใบสั่งซื้อ")
    ap.add_argument("--overdue", action="store_true", help="r2: เฉพาะที่เกินกำหนด")
    ap.add_argument("--only-open", action="store_true", help="r3: เฉพาะใบที่ยังค้างรับ")
    ap.add_argument("--sort", default="lastrcv")
    ap.add_argument("-o", "--out", default="")
    a = ap.parse_args(argv)

    dto = a.dto or dt.date.today().isoformat()
    dfrom = a.dfrom or (dt.date.fromisoformat(dto) - dt.timedelta(days=30)).isoformat()
    out = a.out or None
    if a.which == "r1":
        path = export.r1(dfrom, dto, a.supplier, a.buyer, a.q, out)
    elif a.which == "r2":
        basis = a.basis if (a.dfrom and a.dto) else ""
        path = export.r2(a.supplier, a.buyer, a.q, a.overdue, a.kind,
                         a.dfrom, a.dto, basis, out)
    else:
        path = export.r3(dfrom, dto, a.supplier, a.buyer, a.q,
                         a.sort, a.only_open, a.kind, out)
    print(path)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        raise SystemExit(_report(sys.argv[2:]))
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8080"))
    if host == "0.0.0.0":  # noqa: S104
        print(f"เปิดให้เครื่องอื่นในวงแลนเข้าได้ที่พอร์ต {port}")
        print("หมายเหตุ: แอปนี้ยังไม่มีระบบล็อกอิน ใครเปิด URL ได้ก็เห็นข้อมูลทั้งหมด")
    uvicorn.run("app.main:app", host=host, port=port, reload=False)
