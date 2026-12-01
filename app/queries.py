"""คิวรีสำหรับเว็บแอป — อ่านจากคลังข้อมูลในเครื่องเท่านั้น ไม่แตะ ERP"""
from __future__ import annotations

import datetime as dt

from etl import warehouse


def _range(date_from: str, date_to: str) -> dict:
    return {"a": date_from, "b": (dt.date.fromisoformat(date_to) + dt.timedelta(days=1)).isoformat()}


def _filters(supplier: str, buyer: str, q: str, prefix: str = "") -> tuple[str, dict]:
    where, params = "", {}
    if supplier:
        where += f" AND {prefix}SupCd = :sup"
        params["sup"] = supplier
    if buyer:
        where += f" AND {prefix}Buyer = :buy"
        params["buy"] = buyer
    if q:
        where += (f" AND ({prefix}PdtCd LIKE :q OR {prefix}PdtNam LIKE :q"
                  f" OR {prefix}PoNo LIKE :q OR {prefix}SupNam LIKE :q)")
        params["q"] = f"%{q}%"
    return where, params


def summary(date_from: str, date_to: str) -> dict:
    eng = warehouse.engine()
    p = _range(date_from, date_to)

    po = warehouse.read(eng, """
        SELECT COUNT(DISTINCT PoNo) docs, COUNT(*) lines, SUM(OrderAmt) amt
        FROM fact_po_line WHERE PoDat >= :a AND PoDat < :b""", p)[0]
    rcv = warehouse.read(eng, """
        SELECT COUNT(DISTINCT RcvNo) docs, COUNT(*) lines, SUM(Amt) amt
        FROM fact_rcv_line WHERE RcvDat >= :a AND RcvDat < :b AND DocTyp = 'R'""", p)[0]
    ret = warehouse.read(eng, """
        SELECT COUNT(*) lines, SUM(Amt) amt FROM fact_rcv_line
        WHERE RcvDat >= :a AND RcvDat < :b AND DocTyp = 'T'""", p)[0]
    op = warehouse.read(eng, """
        SELECT COUNT(*) lines, SUM(OpenAmt) amt,
               SUM(CASE WHEN OverdueDays > 0 THEN 1 ELSE 0 END) od_lines,
               SUM(CASE WHEN OverdueDays > 0 THEN OpenAmt ELSE 0 END) od_amt
        FROM fact_po_line WHERE IsOpen = 1 AND DocKind = 'ใบสั่งซื้อ'""")[0]
    ontime = warehouse.read(eng, """
        SELECT SUM(CASE WHEN DaysLate <= 0 THEN 1 ELSE 0 END) ok, COUNT(*) n
        FROM fact_rcv_line
        WHERE RcvDat >= :a AND RcvDat < :b AND DocTyp = 'R' AND DaysLate IS NOT NULL""", p)[0]
    dq = warehouse.read(eng, """
        SELECT CheckName, Severity, Description, COUNT(*) n
        FROM dq_issue GROUP BY CheckName, Severity, Description ORDER BY n DESC""")

    return {
        "po": po, "rcv": rcv, "ret": ret, "open": op,
        "ontime_pct": (ontime["ok"] / ontime["n"]) if ontime["n"] else None,
        "ontime_n": ontime["n"],
        "dq": dq,
    }


def monthly(months: int = 12) -> list[dict]:
    eng = warehouse.engine()
    po = {r["PoYm"]: r for r in warehouse.read(eng, """
        SELECT PoYm, SUM(OrderAmt) amt, COUNT(DISTINCT PoNo) docs
        FROM fact_po_line WHERE PoYm IS NOT NULL GROUP BY PoYm""")}
    rc = {r["RcvYm"]: r for r in warehouse.read(eng, """
        SELECT RcvYm, SUM(Amt) amt, COUNT(DISTINCT RcvNo) docs
        FROM fact_rcv_line WHERE RcvYm IS NOT NULL GROUP BY RcvYm""")}
    keys = sorted(set(po) | set(rc))[-months:]
    return [{
        "ym": k,
        "po_amt": float((po.get(k) or {}).get("amt") or 0),
        "po_docs": int((po.get(k) or {}).get("docs") or 0),
        "rcv_amt": float((rc.get(k) or {}).get("amt") or 0),
        "rcv_docs": int((rc.get(k) or {}).get("docs") or 0),
    } for k in keys]


def receipts(date_from, date_to, supplier="", buyer="", q="", limit=5000) -> list[dict]:
    eng = warehouse.engine()
    p = _range(date_from, date_to)
    # fact_rcv_line ไม่มีคอลัมน์ Buyer จึงกรองผู้สั่งซื้อผ่านใบ PO
    where, fp = _filters(supplier, "", q)
    if buyer:
        where += " AND PoNo IN (SELECT PoNo FROM fact_po_line WHERE Buyer = :buy)"
        fp["buy"] = buyer
    return warehouse.read(eng, f"""
        SELECT * FROM fact_rcv_line
        WHERE RcvDat >= :a AND RcvDat < :b {where}
        ORDER BY RcvDat DESC, RcvNo, RcvSeq LIMIT {int(limit)}""", {**p, **fp})


# เกณฑ์วันที่ของหน้าค้างรับ ว่าจะนับ "อยู่ในช่วง" จากวันไหน
OPEN_BASIS = {
    "ship": "ShipDat",   # กำหนดส่ง — ของที่นัดส่งในช่วงนี้แต่ยังไม่มา
    "po": "PoDat",       # วันที่เปิดใบสั่งซื้อ
}


AGING = [
    ("notdue", "ยังไม่ถึงกำหนด", "(OverdueDays IS NULL OR OverdueDays <= 0)"),
    ("d1_7",   "เกิน 1-7 วัน",   "OverdueDays BETWEEN 1 AND 7"),
    ("d8_30",  "เกิน 8-30 วัน",  "OverdueDays BETWEEN 8 AND 30"),
    ("d31_60", "เกิน 31-60 วัน", "OverdueDays BETWEEN 31 AND 60"),
    ("d60up",  "เกิน 60 วัน",    "OverdueDays > 60"),
]
_AGING_SQL = {k: cond for k, _, cond in AGING}


def _open_where(supplier, buyer, q, overdue_only, kind, date_from, date_to,
                basis, aging="") -> tuple[str, dict]:
    """ประกอบเงื่อนไขของหน้าค้างรับ ใช้ร่วมกันทั้งตารางและการ์ดสรุป

    ต้องเป็นตัวเดียวกัน ไม่งั้นตัวเลขบนการ์ดกับในตารางจะไม่ตรงกัน
    ซึ่งเป็นอาการที่ทำให้ผู้ใช้เลิกเชื่อรายงานทั้งหน้า
    """
    where, fp = _filters(supplier, buyer, q)
    if kind:
        where += " AND DocKind = :kind"
        fp["kind"] = kind
    if overdue_only:
        where += " AND OverdueDays > 0"
    col = OPEN_BASIS.get(basis)
    if col and date_from and date_to:
        where += f" AND {col} >= :a AND {col} < :b"
        fp.update(_range(date_from, date_to))
    if aging in _AGING_SQL:
        where += f" AND {_AGING_SQL[aging]}"
    return where, fp


def open_summary(supplier="", buyer="", q="", overdue_only=False,
                 kind="ใบสั่งซื้อ", date_from="", date_to="", basis="",
                 aging="") -> dict:
    """ตัวเลขสรุปของหน้าค้างรับ คิดจากเงื่อนไขเดียวกับตารางที่กำลังแสดงอยู่"""
    eng = warehouse.engine()
    where, fp = _open_where(supplier, buyer, q, overdue_only, kind,
                            date_from, date_to, basis, aging)
    base = f"FROM fact_po_line WHERE IsOpen = 1 {where}"

    tot = warehouse.read(eng, f"""
        SELECT COUNT(*) Lines, COUNT(DISTINCT PoNo) Docs, SUM(OpenAmt) Amt,
               SUM(CASE WHEN OverdueDays > 0 THEN 1 ELSE 0 END) OdLines,
               SUM(CASE WHEN OverdueDays > 0 THEN OpenAmt ELSE 0 END) OdAmt,
               MAX(OverdueDays) MaxOd {base}""", fp)[0]

    worst = warehouse.read(eng, f"""
        SELECT PoNo, SupNam, OverdueDays, OpenAmt {base} AND OverdueDays > 0
        ORDER BY OverdueDays DESC LIMIT 1""", fp)
    top = warehouse.read(eng, f"""
        SELECT SupNam, SupCd, SUM(OpenAmt) Amt, COUNT(DISTINCT PoNo) Docs {base}
        GROUP BY SupCd, SupNam ORDER BY SUM(OpenAmt) DESC LIMIT 1""", fp)

    buckets = []
    for key, label, cond in AGING:
        r = warehouse.read(eng, f"""
            SELECT COUNT(*) Lines, COUNT(DISTINCT PoNo) Docs, SUM(OpenAmt) Amt
            {base} AND {cond}""", fp)[0]
        buckets.append({"key": key, "label": label, "lines": r["Lines"],
                        "docs": r["Docs"], "amt": float(r["Amt"] or 0)})

    return {"total": tot, "worst": worst[0] if worst else None,
            "top_supplier": top[0] if top else None, "aging": buckets}


def open_docs(supplier="", buyer="", q="", overdue_only=False,
              kind="ใบสั่งซื้อ", date_from="", date_to="", basis="",
              aging="", limit=5000) -> list[dict]:
    """ของค้างรับ สรุปเป็นระดับ 'ใบสั่งซื้อ'

    นับเฉพาะบรรทัดที่ยังค้างจริง (IsOpen = 1) ดังนั้นมูลค่าและจำนวนรายการ
    ที่เห็นคือยอดค้างล้วน ๆ ไม่ปนบรรทัดที่ปิดไปแล้วในใบเดียวกัน

    basis ว่างไว้ = ไม่กรองวันที่ คือดูยอดค้างทั้งระบบ ณ ปัจจุบัน
    ของค้างไม่มี "วันที่ของตัวมันเอง" จึงต้องเลือกว่าจะวัดจากกำหนดส่ง
    หรือจากวันที่เปิดใบสั่งซื้อ สองอย่างนี้ให้คำตอบคนละชุดกัน
    """
    eng = warehouse.engine()
    where, fp = _open_where(supplier, buyer, q, overdue_only, kind,
                            date_from, date_to, basis, aging)
    return warehouse.read(eng, f"""
        SELECT PoNo, MIN(DocKind) DocKind, MIN(PoDat) PoDat, MIN(Buyer) Buyer,
               MIN(SupCd) SupCd, MIN(SupNam) SupNam,
               COUNT(*) OpenLines, SUM(OpenAmt) OpenAmt, SUM(OrderAmt) OrderAmt,
               MIN(ShipDat) ShipDat, MAX(OverdueDays) OverdueDays,
               MAX(LastRcvDat) LastRcvDat, SUM(RcvDocCount) RcvDocCount
        FROM fact_po_line WHERE IsOpen = 1 {where}
        GROUP BY PoNo
        ORDER BY MIN(ShipDat), PoNo LIMIT {int(limit)}""", fp)


def open_total(kind="ใบสั่งซื้อ") -> dict:
    """ยอดค้างทั้งระบบ ไม่กรองอะไรเลย ใช้เทียบให้เห็นว่ากรองแล้วเหลือสัดส่วนเท่าไหร่"""
    w, fp = ("", {})
    if kind:
        w, fp = " AND DocKind = :kind", {"kind": kind}
    return warehouse.read(warehouse.engine(), f"""
        SELECT COUNT(*) Lines, SUM(OpenAmt) Amt, COUNT(DISTINCT PoNo) Docs
        FROM fact_po_line WHERE IsOpen = 1 {w}""", fp)[0]


def suppliers() -> list[dict]:
    return warehouse.read(warehouse.engine(), """
        SELECT SupCd, SupNam, COUNT(*) n FROM fact_po_line
        WHERE SupNam IS NOT NULL GROUP BY SupCd, SupNam ORDER BY SupNam""")


def buyers() -> list[dict]:
    return warehouse.read(warehouse.engine(), """
        SELECT Buyer, COUNT(*) n FROM fact_po_line
        WHERE Buyer IS NOT NULL AND Buyer <> '' GROUP BY Buyer ORDER BY Buyer""")


def data_range() -> dict:
    r = warehouse.read(warehouse.engine(), """
        SELECT MIN(RcvDat) lo, MAX(RcvDat) hi FROM fact_rcv_line""")[0]
    return {"lo": str(r["lo"] or "")[:10], "hi": str(r["hi"] or "")[:10]}


# เรียงลำดับที่เลือกได้จากหน้าเว็บ — จำกัดไว้เป็นรายการตายตัว ไม่รับค่าดิบจากผู้ใช้
PO_SORTS = {
    "lastrcv": "LastRcvDat DESC NULLS LAST, PoDat DESC",
    "podat": "PoDat DESC, PoNo DESC",
    "ship": "ShipDat, PoNo",
    "openamt": "OpenAmt DESC",
}


def po_docs(date_from, date_to, supplier="", buyer="", q="",
            sort="lastrcv", only_open=False, kind="ใบสั่งซื้อ", limit=5000) -> list[dict]:
    """รายการสั่งซื้อระดับ 'ใบ' สำหรับตารางหลักของหน้าสั่งซื้อ"""
    eng = warehouse.engine()
    p = _range(date_from, date_to)
    where, fp = _filters(supplier, buyer, q)
    if kind:
        where += " AND DocKind = :kind"
        fp["kind"] = kind
    order = PO_SORTS.get(sort, PO_SORTS["lastrcv"])
    # SQLite รองรับ NULLS LAST แต่ SQL Server ไม่รองรับ จึงเลี่ยงด้วยคอลัมน์ช่วย
    order = order.replace("LastRcvDat DESC NULLS LAST",
                          "CASE WHEN LastRcvDat IS NULL THEN 1 ELSE 0 END, LastRcvDat DESC")
    having = " HAVING SUM(IsOpen) > 0" if only_open else ""
    return warehouse.read(eng, f"""
        SELECT PoNo, DocKind, MIN(PoDat) PoDat, MIN(Buyer) Buyer,
               MIN(SupCd) SupCd, MIN(SupNam) SupNam,
               COUNT(*) Lines, SUM(OrderAmt) OrderAmt, SUM(RcvAmt) RcvAmt,
               SUM(OpenAmt) OpenAmt, MIN(ShipDat) ShipDat,
               MAX(LastRcvDat) LastRcvDat, SUM(RcvDocCount) RcvDocCount,
               SUM(IsOpen) OpenLines, MAX(OverdueDays) OverdueDays,
               CASE WHEN SUM(IsOpen) > 0 THEN 'ค้างรับ' ELSE 'ปิด' END ErpStatus
        FROM fact_po_line
        WHERE PoDat >= :a AND PoDat < :b {where}
        GROUP BY PoNo, DocKind {having}
        ORDER BY {order} LIMIT {int(limit)}""", {**p, **fp})


def po_detail(pono: str) -> dict:
    """รายละเอียดของใบสั่งซื้อหนึ่งใบ พร้อมใบรับเข้าที่อ้างถึง สำหรับ drilldown"""
    eng = warehouse.engine()
    return {
        "lines": warehouse.read(eng, """
            SELECT PoSeq, PdtCd, PdtNam, OrderQty, Unit, Price, OrderAmt,
                   RcvQty, RetQty, OpenQty, FillPct, LineStatus, ShipDat,
                   LastRcvDat, RcvDocCount, OverdueDays
            FROM fact_po_line WHERE PoNo = :p ORDER BY CAST(PoSeq AS INTEGER)""",
            {"p": pono}),
        "receipts": warehouse.read(eng, """
            SELECT RcvNo, RcvDat, DocTypName, PoSeq, PdtCd, PdtNam, Qty, Unit,
                   Price, Amt, LocCd, DaysLate, SupDocNo, Enterer
            FROM fact_rcv_line WHERE PoNo = :p
            ORDER BY RcvDat, RcvNo, RcvSeq""", {"p": pono}),
    }


def rcv_docs(date_from, date_to, supplier="", buyer="", q="", limit=5000) -> list[dict]:
    """ใบรับเข้าระดับ 'ใบ' — ตารางหลักของหน้าใบรับเข้า

    ไม่รวมยอดจำนวนที่ระดับใบ เพราะแต่ละบรรทัดอาจคนละหน่วย (หลา เมตร กก. ใบ)
    บวกกันแล้วไม่มีความหมาย รวมเฉพาะมูลค่าซึ่งเป็นบาทเหมือนกันทุกบรรทัด
    """
    eng = warehouse.engine()
    p = _range(date_from, date_to)
    where, fp = _filters(supplier, "", q)
    if buyer:
        where += " AND PoNo IN (SELECT PoNo FROM fact_po_line WHERE Buyer = :buy)"
        fp["buy"] = buyer
    return warehouse.read(eng, f"""
        SELECT RcvNo, MIN(RcvDat) RcvDat, MIN(DocTypName) DocTypName,
               MIN(PoNo) PoNo, MIN(PoDat) PoDat, MIN(SupCd) SupCd, MIN(SupNam) SupNam,
               COUNT(*) Lines, SUM(Amt) Amt,
               MIN(SupDocNo) SupDocNo, MAX(DaysLate) DaysLate,
               MIN(Enterer) Enterer, MIN(Rem) Rem
        FROM fact_rcv_line
        WHERE RcvDat >= :a AND RcvDat < :b {where}
        GROUP BY RcvNo
        ORDER BY MIN(RcvDat) DESC, RcvNo DESC LIMIT {int(limit)}""", {**p, **fp})


def rcv_doc_detail(rcvno: str) -> list[dict]:
    """รายการสินค้าในใบรับเข้าหนึ่งใบ สำหรับ drilldown"""
    return warehouse.read(warehouse.engine(), """
        SELECT RcvSeq, PoSeq, PdtCd, PdtNam, Qty, Unit, Price, Amt,
               ShipDat, DaysLate
        FROM fact_rcv_line WHERE RcvNo = :r ORDER BY CAST(RcvSeq AS INTEGER)""",
        {"r": rcvno})
