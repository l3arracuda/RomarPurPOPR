"""ประกอบไฟล์ Excel ให้ตรงกับสิ่งที่ผู้ใช้เห็นบนหน้าจอ ณ ขณะที่กดปุ่ม

หลักการเดียวของไฟล์นี้: ห้ามมีคิวรีของตัวเอง ต้องเรียก app.queries ตัวเดียว
กับที่หน้าเว็บเรียก ต่างกันแค่ไฟล์กางถึงระดับบรรทัดส่วนบนจอสรุปเป็นระดับใบ
ก่อนหน้านี้แยกกันเขียน ผลคือตัวกรองบนจอหลายตัวหายไปจากไฟล์โดยไม่มีใครรู้
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from etl import report, warehouse

from . import queries

KEEP_DAYS = 7


def prune(days: int = KEEP_DAYS) -> int:
    """ลบไฟล์เก่าในโฟลเดอร์ out ทุกครั้งที่ออกรายงานใหม่

    ทุกครั้งที่มีคนกดปุ่มจะเกิดไฟล์ค้างไว้บนเครื่องเซิร์ฟเวอร์หนึ่งไฟล์
    ถ้าไม่เก็บกวาดก็โตไปเรื่อย ๆ ผู้ใช้โหลดไฟล์ไปแล้วจึงไม่ต้องเก็บนาน
    """
    cut = dt.datetime.now() - dt.timedelta(days=days)
    n = 0
    for f in report.OUT.glob("*.xlsx"):
        try:
            if dt.datetime.fromtimestamp(f.stat().st_mtime) < cut:
                f.unlink()
                n += 1
        except OSError:
            pass          # ไฟล์กำลังถูกเปิดอยู่ ข้ามไป รอบหน้าค่อยลบ
    return n


def _sup_name(code: str) -> str:
    if not code:
        return ""
    r = warehouse.read(warehouse.engine(),
                       "SELECT MIN(SupNam) n FROM fact_po_line WHERE SupCd = :s",
                       {"s": code})
    return (r[0]["n"].strip() if r and r[0]["n"] else code)


def _note(title: str, conds: list[str], rows: list[dict], money: str = "") -> str:
    """บรรทัดหัวกระดาษ — ต้องเขียนเงื่อนไขที่ใช้จริงครบทุกตัว

    ไฟล์ Excel ถูกส่งต่อทางอีเมลและแชท คนที่เปิดอ่านมักไม่ใช่คนที่กดดาวน์โหลด
    ถ้าหัวกระดาษไม่บอกว่ากรองอะไรไว้ เขาจะเข้าใจว่านี่คือข้อมูลทั้งหมด
    """
    parts = [title, f"ออกเมื่อ {dt.datetime.now():%d/%m/%Y %H:%M}"]
    parts += conds or ["ไม่ได้กรองเพิ่ม"]
    parts.append(f"{len(rows):,} บรรทัด")
    if money:
        parts.append(f"รวม {sum(float(r[money] or 0) for r in rows):,.2f} บาท")
    return "  |  ".join(parts)


def _common(supplier: str, buyer: str, q: str) -> list[str]:
    c = []
    if supplier:
        c.append(f"ผู้ขาย {_sup_name(supplier)} ({supplier})")
    if buyer:
        c.append(f"ผู้สั่งซื้อ {buyer}")
    if q:
        c.append(f"คำค้น “{q}”")
    return c


def r1(date_from: str, date_to: str, supplier: str = "", buyer: str = "",
       q: str = "", out: str | None = None) -> Path:
    """R1 — ใบรับเข้า ระดับบรรทัด ตรงกับตารางหน้า 'ใบรับเข้า'"""
    rows = queries.receipts(date_from, date_to, supplier, buyer, q, limit=None)
    conds = [f"วันที่รับ {_th(date_from)} ถึง {_th(date_to)}"] + _common(supplier, buyer, q)
    note = _note("รายงานใบรับเข้าซื้อ", conds, rows, "Amt") + \
        "  |  ยอดส่งคืนแสดงเป็นจำนวนติดลบ"
    path = Path(out) if out else report.OUT / _name("R1_ใบรับเข้า", date_from, date_to)
    prune()
    return report.build(path, "ใบรับเข้า", report.R1_COLS, rows, note,
                        money_cols={"Qty", "Amt"})


def r2(supplier: str = "", buyer: str = "", q: str = "", overdue_only: bool = False,
       kind: str = "ใบสั่งซื้อ", date_from: str = "", date_to: str = "",
       basis: str = "", out: str | None = None) -> Path:
    """R2 — ค้างรับ ระดับบรรทัด ตรงกับตารางหน้า 'ค้างรับ'"""
    rows = queries.open_lines(supplier, buyer, q, overdue_only, kind,
                              date_from, date_to, basis)
    label = {"ship": "กำหนดส่ง", "po": "วันที่ใบสั่งซื้อ"}.get(basis)
    conds = []
    if label and date_from and date_to:
        conds.append(f"{label} {_th(date_from)} ถึง {_th(date_to)}")
    else:
        conds.append("ยอดค้างทั้งระบบ ไม่กรองช่วงวันที่")
    if kind:
        conds.append(f"ชนิดเอกสาร {kind}")
    if overdue_only:
        conds.append("เฉพาะที่เกินกำหนดส่งแล้ว")
    conds += _common(supplier, buyer, q)
    od = [r for r in rows if (r["OverdueDays"] or 0) > 0]
    note = _note("รายงานของค้างรับ", conds, rows, "OpenAmt") + (
        f"  |  เกินกำหนด {len(od):,} บรรทัด "
        f"{sum(float(r['OpenAmt'] or 0) for r in od):,.2f} บาท"
        "  |  ข้อมูลเริ่มปี 2024 (ปี 2021-2023 สูญหายจากไวรัส)")
    path = Path(out) if out else report.OUT / _name("R2_ค้างรับ", date_from, date_to)
    prune()
    return report.build(path, "ค้างรับ", report.R2_COLS, rows, note,
                        money_cols={"OrderQty", "RcvQty", "OpenQty", "OpenAmt"},
                        highlight="OverdueDays")


def r3(date_from: str, date_to: str, supplier: str = "", buyer: str = "", q: str = "",
       sort: str = "lastrcv", only_open: bool = False, kind: str = "ใบสั่งซื้อ",
       out: str | None = None) -> Path:
    """R3 — ใบสั่งซื้อ ระดับบรรทัด ตรงกับตารางหน้า 'สั่งซื้อ (PO)'

    ต่างจาก R2 ตรงที่รวมใบที่รับครบแล้วด้วย ไม่ใช่เฉพาะที่ยังค้าง
    """
    rows = queries.po_lines(date_from, date_to, supplier, buyer, q,
                            sort, only_open, kind)
    conds = [f"วันที่ใบสั่งซื้อ {_th(date_from)} ถึง {_th(date_to)}"]
    if kind:
        conds.append(f"ชนิดเอกสาร {kind}")
    if only_open:
        conds.append("เฉพาะใบที่ยังค้างรับ")
    conds += _common(supplier, buyer, q)
    note = _note("รายงานใบสั่งซื้อ", conds, rows, "OrderAmt") + (
        f"  |  ค้างรวม {sum(float(r['OpenAmt'] or 0) for r in rows):,.2f} บาท")
    path = Path(out) if out else report.OUT / _name("R3_สั่งซื้อ", date_from, date_to)
    prune()
    return report.build(path, "ใบสั่งซื้อ", report.R3_COLS, rows, note,
                        money_cols={"OrderQty", "OrderAmt", "RcvQty", "RcvAmt",
                                    "OpenQty", "OpenAmt"},
                        highlight="OverdueDays")


def _name(prefix: str, date_from: str, date_to: str) -> str:
    span = f"_{date_from}_ถึง_{date_to}" if date_from and date_to else "_ทั้งหมด"
    return f"{prefix}{span}_{report.stamp()}.xlsx"


def _th(d: str) -> str:
    try:
        return dt.date.fromisoformat(d).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return d or "-"
