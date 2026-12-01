"""ตัวเขียนไฟล์ Excel — รูปแบบคอลัมน์และการจัดหน้าเท่านั้น

โมดูลนี้ไม่รู้จักเงื่อนไขการกรองและไม่ยิงคิวรีเอง รับแถวที่คัดมาแล้วมาเขียน
อย่างเดียว การคัดแถวอยู่ที่ app/queries.py ซึ่งเป็นตัวเดียวกับที่หน้าเว็บใช้
จะได้ไม่มีทางที่ไฟล์กับหน้าจอจะคัดข้อมูลคนละชุดกัน (เคยเป็นมาแล้ว)

ประกอบไฟล์จริงที่ app/export.py
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import xlsxwriter

from . import config

OUT = config.ROOT / "out"

# (หัวคอลัมน์, ชื่อฟิลด์, ความกว้าง, รูปแบบ)
R1_COLS = [
    ("วันที่รับ", "RcvDat", 11, "date"), ("เลขที่ใบรับ", "RcvNo", 14, None),
    ("ประเภท", "DocTypName", 11, None), ("เลขที่ PO", "PoNo", 14, None),
    ("วันที่ PO", "PoDat", 11, "date"), ("ผู้ขาย", "SupNam", 32, None),
    ("รหัสสินค้า", "PdtCd", 19, None), ("ชื่อสินค้า", "PdtNam", 36, None),
    ("จำนวนรับ", "Qty", 12, "qty"), ("หน่วย", "Unit", 8, None),
    ("ราคา", "Price", 10, "qty"), ("มูลค่า", "Amt", 14, "money"),
    ("กำหนดส่ง", "ShipDat", 11, "date"),
    ("ช้า(วัน)", "DaysLate", 9, "int"), ("เอกสารผู้ขาย", "SupDocNo", 13, None),
    ("ผู้บันทึก", "Enterer", 12, None), ("หมายเหตุ", "Rem", 40, None),
]

R2_COLS = [
    ("เลขที่ PO", "PoNo", 14, None), ("ชนิดเอกสาร", "DocKind", 12, None),
    ("วันที่ PO", "PoDat", 11, "date"),
    ("ผู้สั่ง", "Buyer", 12, None), ("ผู้ขาย", "SupNam", 32, None),
    ("ลำดับ", "PoSeq", 7, None), ("รหัสสินค้า", "PdtCd", 19, None),
    ("ชื่อสินค้า", "PdtNam", 36, None), ("กำหนดส่ง", "ShipDat", 11, "date"),
    ("จำนวนสั่ง", "OrderQty", 12, "qty"), ("รับแล้ว", "RcvQty", 12, "qty"),
    ("ส่งคืน", "RetQty", 11, "qty"), ("รับสุทธิ", "RcvQtyNet", 12, "qty"),
    ("คงค้าง", "OpenQty", 12, "qty"), ("หน่วย", "Unit", 8, None),
    ("ราคา", "Price", 10, "qty"), ("มูลค่าค้าง", "OpenAmt", 14, "money"),
    ("%รับ", "FillPct", 8, "pct"), ("สถานะ", "LineStatus", 12, None),
    ("เกินกำหนด(วัน)", "OverdueDays", 14, "int"),
    ("รับล่าสุด", "LastRcvDat", 11, "date"), ("จำนวนครั้งที่รับ", "RcvDocCount", 15, "int"),
]

# หน้าสั่งซื้อแสดงทั้งใบที่ปิดแล้วและที่ยังค้าง จึงต้องมีมูลค่าสั่งและมูลค่ารับ
# ซึ่ง R2 ไม่มี เพราะ R2 สนใจเฉพาะส่วนที่ยังค้าง
R3_COLS = [
    ("เลขที่ PO", "PoNo", 14, None), ("ชนิดเอกสาร", "DocKind", 12, None),
    ("วันที่ PO", "PoDat", 11, "date"),
    ("ผู้สั่ง", "Buyer", 12, None), ("ผู้ขาย", "SupNam", 32, None),
    ("ลำดับ", "PoSeq", 7, None), ("รหัสสินค้า", "PdtCd", 19, None),
    ("ชื่อสินค้า", "PdtNam", 36, None), ("กำหนดส่ง", "ShipDat", 11, "date"),
    ("จำนวนสั่ง", "OrderQty", 12, "qty"), ("หน่วย", "Unit", 8, None),
    ("ราคา", "Price", 10, "qty"), ("มูลค่าสั่ง", "OrderAmt", 14, "money"),
    ("รับแล้ว", "RcvQty", 12, "qty"), ("ส่งคืน", "RetQty", 11, "qty"),
    ("รับสุทธิ", "RcvQtyNet", 12, "qty"), ("มูลค่ารับ", "RcvAmt", 14, "money"),
    ("คงค้าง", "OpenQty", 12, "qty"), ("มูลค่าค้าง", "OpenAmt", 14, "money"),
    ("%รับ", "FillPct", 8, "pct"), ("สถานะ", "LineStatus", 12, None),
    ("เกินกำหนด(วัน)", "OverdueDays", 14, "int"),
    ("รับล่าสุด", "LastRcvDat", 11, "date"), ("จำนวนครั้งที่รับ", "RcvDocCount", 15, "int"),
]


def _write_sheet(wb, name, cols, rows, note, money_cols=()):
    ws = wb.add_worksheet(name)
    f = {
        "head": wb.add_format({"bold": True, "bg_color": "#2F5496", "font_color": "white",
                               "border": 1, "align": "center", "valign": "vcenter",
                               "text_wrap": True}),
        "note": wb.add_format({"italic": True, "font_color": "#666666"}),
        "date": wb.add_format({"num_format": "dd/mm/yyyy"}),
        "qty": wb.add_format({"num_format": "#,##0.00"}),
        "money": wb.add_format({"num_format": "#,##0.00"}),
        "int": wb.add_format({"num_format": "#,##0"}),
        "pct": wb.add_format({"num_format": "0.0%"}),
        None: wb.add_format({}),
        "total": wb.add_format({"bold": True, "num_format": "#,##0.00", "top": 1}),
        "totlbl": wb.add_format({"bold": True, "top": 1}),
    }
    ws.write(0, 0, note, f["note"])
    for i, (title, _, width, _fmt) in enumerate(cols):
        ws.write(2, i, title, f["head"])
        ws.set_column(i, i, width)
    ws.freeze_panes(3, 0)
    ws.autofilter(2, 0, 2 + len(rows), len(cols) - 1)

    for r, row in enumerate(rows, start=3):
        for c, (_t, field, _w, fmt) in enumerate(cols):
            v = row.get(field)
            if isinstance(v, str):
                # ค่าจาก ERP เป็น CHAR จึงมีช่องว่างต่อท้ายติดมาด้วย บนหน้าเว็บ
                # HTML ยุบช่องว่างให้เองเลยไม่มีใครเห็น แต่ใน Excel มันค้างอยู่จริง
                # แล้วไปทำให้ VLOOKUP และตัวกรองหาไม่เจอ
                v = v.strip()
            if isinstance(v, str) and fmt == "date":
                try:
                    v = dt.datetime.fromisoformat(v)
                except ValueError:
                    v = None
            if v is None:
                ws.write_blank(r, c, None, f[fmt])
            elif isinstance(v, dt.datetime):
                ws.write_datetime(r, c, v, f["date"])
            else:
                ws.write(r, c, v, f[fmt])

    if rows:
        last = 3 + len(rows)
        ws.write(last, 0, f"รวม {len(rows):,} บรรทัด", f["totlbl"])
        for c, (_t, field, _w, _f) in enumerate(cols):
            if field in money_cols:
                ws.write_formula(last, c, f"=SUBTOTAL(109,{_a1(3,c)}:{_a1(last-1,c)})",
                                 f["total"])
    return ws


def _a1(row: int, col: int) -> str:
    s = ""
    col += 1
    while col:
        col, rem = divmod(col - 1, 26)
        s = chr(65 + rem) + s
    return f"{s}{row + 1}"


def stamp() -> str:
    """ละเอียดถึงวินาที ไม่งั้นกดสองครั้งในนาทีเดียวกันไฟล์จะทับกัน"""
    return dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def build(path: Path, sheet: str, cols, rows, note: str,
          money_cols=(), highlight: str = "") -> Path:
    """เขียนแถวที่คัดมาแล้วลงไฟล์ Excel

    highlight = ชื่อฟิลด์ตัวเลข ถ้า > 0 จะระบายพื้นหลังแถวนั้นเป็นสีแดงอ่อน
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(path, {"default_date_format": "dd/mm/yyyy"})
    ws = _write_sheet(wb, sheet, cols, rows, note, money_cols)
    if rows and highlight:
        col = [c[1] for c in cols].index(highlight)
        ws.conditional_format(3, 0, 2 + len(rows), len(cols) - 1, {
            "type": "formula",
            "criteria": f"=${_a1(0, col)[:-1]}4>0",
            "format": wb.add_format({"bg_color": "#FFE3E3"}),
        })
    wb.close()
    return path
