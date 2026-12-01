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


def receipts(date_from, date_to, supplier="", buyer="", q="",
             limit: int | None = 5000) -> list[dict]:
    """ใบรับเข้าระดับ 'บรรทัด' — ตัวเดียวกับที่ไฟล์ Excel ใช้

    เรียงเหมือน rcv_docs บนจอ แล้วค่อยไล่ตามลำดับบรรทัดในใบ
    limit = None คือไม่จำกัด ใช้ตอนออกไฟล์ซึ่งต้องได้ครบทุกบรรทัด
    """
    eng = warehouse.engine()
    p = _range(date_from, date_to)
    # fact_rcv_line ไม่มีคอลัมน์ Buyer จึงกรองผู้สั่งซื้อผ่านใบ PO
    where, fp = _filters(supplier, "", q)
    if buyer:
        where += " AND PoNo IN (SELECT PoNo FROM fact_po_line WHERE Buyer = :buy)"
        fp["buy"] = buyer
    cap = "" if limit is None else f" LIMIT {int(limit)}"
    return warehouse.read(eng, f"""
        SELECT * FROM fact_rcv_line
        WHERE RcvDat >= :a AND RcvDat < :b {where}
        ORDER BY RcvDat DESC, RcvNo DESC, CAST(RcvSeq AS INTEGER){cap}""", {**p, **fp})


# เกณฑ์วันที่ของหน้าค้างรับ ว่าจะนับ "อยู่ในช่วง" จากวันไหน
OPEN_BASIS = {
    "ship": "ShipDat",   # กำหนดส่ง — ของที่นัดส่งในช่วงนี้แต่ยังไม่มา
    "po": "PoDat",       # วันที่เปิดใบสั่งซื้อ
}


def _open_where(supplier, buyer, q, overdue_only, kind,
                date_from, date_to, basis, prefix: str = "") -> tuple[str, dict]:
    """ประกอบเงื่อนไขของหน้าค้างรับ ใช้ร่วมกันทั้งตาราง การ์ดสรุป และไฟล์ Excel

    ต้องเป็นตัวเดียวกัน ไม่งั้นตัวเลขบนการ์ดกับในตารางจะไม่ตรงกัน
    ซึ่งเป็นอาการที่ทำให้ผู้ใช้เลิกเชื่อรายงานทั้งหน้า
    """
    where, fp = _filters(supplier, buyer, q, prefix)
    if kind:
        where += f" AND {prefix}DocKind = :kind"
        fp["kind"] = kind
    if overdue_only:
        where += f" AND {prefix}OverdueDays > 0"
    col = OPEN_BASIS.get(basis)
    if col and date_from and date_to:
        where += f" AND {prefix}{col} >= :a AND {prefix}{col} < :b"
        fp.update(_range(date_from, date_to))
    return where, fp


def open_summary(supplier="", buyer="", q="", overdue_only=False,
                 kind="ใบสั่งซื้อ", date_from="", date_to="", basis="") -> dict:
    """ตัวเลขสรุปของหน้าค้างรับ คิดจากเงื่อนไขเดียวกับตารางที่กำลังแสดงอยู่"""
    eng = warehouse.engine()
    where, fp = _open_where(supplier, buyer, q, overdue_only, kind,
                            date_from, date_to, basis)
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

    return {"total": tot, "worst": worst[0] if worst else None,
            "top_supplier": top[0] if top else None}


def open_docs(supplier="", buyer="", q="", overdue_only=False,
              kind="ใบสั่งซื้อ", date_from="", date_to="", basis="",
              limit=5000) -> list[dict]:
    """ของค้างรับ สรุปเป็นระดับ 'ใบสั่งซื้อ'

    นับเฉพาะบรรทัดที่ยังค้างจริง (IsOpen = 1) ดังนั้นมูลค่าและจำนวนรายการ
    ที่เห็นคือยอดค้างล้วน ๆ ไม่ปนบรรทัดที่ปิดไปแล้วในใบเดียวกัน

    basis ว่างไว้ = ไม่กรองวันที่ คือดูยอดค้างทั้งระบบ ณ ปัจจุบัน
    ของค้างไม่มี "วันที่ของตัวมันเอง" จึงต้องเลือกว่าจะวัดจากกำหนดส่ง
    หรือจากวันที่เปิดใบสั่งซื้อ สองอย่างนี้ให้คำตอบคนละชุดกัน
    """
    eng = warehouse.engine()
    where, fp = _open_where(supplier, buyer, q, overdue_only, kind,
                            date_from, date_to, basis)
    return warehouse.read(eng, f"""
        SELECT PoNo, MIN(DocKind) DocKind, MIN(PoDat) PoDat, MIN(Buyer) Buyer,
               MIN(SupCd) SupCd, MIN(SupNam) SupNam,
               COUNT(*) OpenLines, SUM(OpenAmt) OpenAmt, SUM(OrderAmt) OrderAmt,
               MIN(ShipDat) ShipDat, MAX(OverdueDays) OverdueDays,
               MAX(LastRcvDat) LastRcvDat, SUM(RcvDocCount) RcvDocCount
        FROM fact_po_line WHERE IsOpen = 1 {where}
        GROUP BY PoNo
        ORDER BY MIN(ShipDat), PoNo LIMIT {int(limit)}""", fp)


def open_lines(supplier="", buyer="", q="", overdue_only=False,
               kind="ใบสั่งซื้อ", date_from="", date_to="", basis="") -> list[dict]:
    """บรรทัดที่ค้างรับชุดเดียวกับตารางบนจอ สำหรับไฟล์ Excel

    join กับคิวรีระดับใบเพื่อให้เรียงตามกำหนดส่งของ 'ใบ' เหมือนบนจอ
    ไม่ใช่ตามกำหนดส่งของแต่ละบรรทัด ซึ่งจะทำให้บรรทัดในใบเดียวกันกระจัดกระจาย
    """
    where, fp = _open_where(supplier, buyer, q, overdue_only, kind,
                            date_from, date_to, basis, prefix="l.")
    inner_where, _ = _open_where(supplier, buyer, q, overdue_only, kind,
                                 date_from, date_to, basis)
    return warehouse.read(warehouse.engine(), f"""
        SELECT l.* FROM fact_po_line l
        JOIN (SELECT PoNo, MIN(ShipDat) ShipDat FROM fact_po_line
              WHERE IsOpen = 1 {inner_where} GROUP BY PoNo) d ON d.PoNo = l.PoNo
        WHERE l.IsOpen = 1 {where}
        ORDER BY d.ShipDat, l.PoNo, CAST(l.PoSeq AS INTEGER)""", fp)


def open_total(kind="ใบสั่งซื้อ") -> dict:
    """ยอดค้างทั้งระบบ ไม่กรองอะไรเลย ใช้เทียบให้เห็นว่ากรองแล้วเหลือสัดส่วนเท่าไหร่"""
    w, fp = ("", {})
    if kind:
        w, fp = " AND DocKind = :kind", {"kind": kind}
    return warehouse.read(warehouse.engine(), f"""
        SELECT COUNT(*) Lines, SUM(OpenAmt) Amt, COUNT(DISTINCT PoNo) Docs
        FROM fact_po_line WHERE IsOpen = 1 {w}""", fp)[0]


def open_bounds(kind="ใบสั่งซื้อ") -> dict:
    """วันแรกและวันสุดท้ายที่เกี่ยวข้องกับของค้าง

    กำหนดส่งอาจเป็นวันในอนาคต จึงต้องถามข้อมูลจริง ไม่ใช่ใช้วันนี้เป็นขอบบน
    ไม่งั้นกดจากการ์ดหน้าภาพรวมแล้วของที่ยังไม่ถึงกำหนดจะหายไป
    """
    w, fp = ("", {})
    if kind:
        w, fp = " AND DocKind = :kind", {"kind": kind}
    r = warehouse.read(warehouse.engine(), f"""
        SELECT MIN(PoDat) PoLo, MAX(PoDat) PoHi, MIN(ShipDat) ShipLo, MAX(ShipDat) ShipHi
        FROM fact_po_line WHERE IsOpen = 1 {w}""", fp)[0]
    lo = min(x for x in (r["PoLo"], r["ShipLo"]) if x)
    hi = max(x for x in (r["PoHi"], r["ShipHi"]) if x)
    return {"lo": str(lo)[:10], "hi": str(hi)[:10]}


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
# เก็บเป็นคู่ (คอลัมน์, ทิศทาง) ไม่ใช่สตริงสำเร็จรูป เพราะไฟล์ Excel ต้องเติม
# คำนำหน้าตาราง (d.) ตอน join เข้ากับรายการระดับใบ จะได้เรียงเหมือนบนจอเป๊ะ
PO_SORTS = {
    "lastrcv": [("LastRcvDat", "DESC NULLS LAST"), ("PoDat", "DESC")],
    "podat": [("PoDat", "DESC"), ("PoNo", "DESC")],
    "ship": [("ShipDat", ""), ("PoNo", "")],
    "openamt": [("OpenAmt", "DESC")],
}


def _po_order(sort: str, prefix: str = "") -> str:
    out = []
    for col, direction in PO_SORTS.get(sort) or PO_SORTS["lastrcv"]:
        # SQLite รองรับ NULLS LAST แต่ SQL Server ไม่รองรับ จึงเลี่ยงด้วยคอลัมน์ช่วย
        if direction == "DESC NULLS LAST":
            out.append(f"CASE WHEN {prefix}{col} IS NULL THEN 1 ELSE 0 END")
            out.append(f"{prefix}{col} DESC")
        else:
            out.append(f"{prefix}{col} {direction}".strip())
    return ", ".join(out)


def _po_docs_sql(date_from, date_to, supplier, buyer, q,
                 only_open, kind, prefix: str = "") -> tuple[str, dict, str]:
    """คิวรีระดับ 'ใบสั่งซื้อ' ตัวเดียวที่ทั้งตารางบนจอและไฟล์ Excel ใช้ร่วมกัน

    คืนค่า (sql, params, where ของระดับบรรทัด) เพื่อให้ตัวเรียกเอา where
    ไปใช้ซ้ำกับตารางบรรทัดได้ โดยไม่ต้องเขียนเงื่อนไขซ้ำให้มีโอกาสเพี้ยนจากกัน
    """
    p = _range(date_from, date_to)
    where, fp = _filters(supplier, buyer, q, prefix)
    if kind:
        where += f" AND {prefix}DocKind = :kind"
        fp["kind"] = kind
    having = " HAVING SUM(IsOpen) > 0" if only_open else ""
    sql = f"""
        SELECT PoNo, DocKind, MIN(PoDat) PoDat, MIN(Buyer) Buyer,
               MIN(SupCd) SupCd, MIN(SupNam) SupNam,
               COUNT(*) Lines, SUM(OrderAmt) OrderAmt, SUM(RcvAmt) RcvAmt,
               SUM(OpenAmt) OpenAmt, MIN(ShipDat) ShipDat,
               MAX(LastRcvDat) LastRcvDat, SUM(RcvDocCount) RcvDocCount,
               SUM(IsOpen) OpenLines, MAX(OverdueDays) OverdueDays,
               CASE WHEN SUM(IsOpen) > 0 THEN 'ค้างรับ' ELSE 'ปิด' END ErpStatus
        FROM fact_po_line
        WHERE PoDat >= :a AND PoDat < :b {where}
        GROUP BY PoNo, DocKind {having}"""
    return sql, {**p, **fp}, where


def po_docs(date_from, date_to, supplier="", buyer="", q="",
            sort="lastrcv", only_open=False, kind="ใบสั่งซื้อ", limit=5000) -> list[dict]:
    """รายการสั่งซื้อระดับ 'ใบ' สำหรับตารางหลักของหน้าสั่งซื้อ"""
    sql, fp, _ = _po_docs_sql(date_from, date_to, supplier, buyer, q, only_open, kind)
    return warehouse.read(warehouse.engine(),
                          f"{sql} ORDER BY {_po_order(sort)} LIMIT {int(limit)}", fp)


def po_lines(date_from, date_to, supplier="", buyer="", q="",
             sort="lastrcv", only_open=False, kind="ใบสั่งซื้อ") -> list[dict]:
    """บรรทัดสินค้าของใบสั่งซื้อชุดเดียวกับที่ตารางบนจอแสดง สำหรับไฟล์ Excel

    ใช้คิวรีระดับใบตัวเดิมมา join เพื่อการันตีว่าได้ใบชุดเดียวกันและเรียง
    ลำดับเหมือนกัน ต่างกันแค่ไฟล์กางรายละเอียดถึงระดับบรรทัด
    """
    # เรียกสองรอบ: รอบแรกเอา where ที่เติม l. ไว้ใช้กับตารางบรรทัด
    # รอบสองเอา sql ดิบ ๆ ไว้เป็นตารางย่อยของใบ (ข้างในไม่มี alias จึงห้ามเติมคำนำหน้า)
    _, fp, where = _po_docs_sql(date_from, date_to, supplier, buyer, q,
                                only_open, kind, prefix="l.")
    inner = _po_docs_sql(date_from, date_to, supplier, buyer, q, only_open, kind)[0]
    return warehouse.read(warehouse.engine(), f"""
        SELECT l.* FROM fact_po_line l
        JOIN ({inner}) d ON d.PoNo = l.PoNo AND d.DocKind = l.DocKind
        WHERE l.PoDat >= :a AND l.PoDat < :b {where}
        ORDER BY {_po_order(sort, "d.")}, l.PoNo, CAST(l.PoSeq AS INTEGER)""", fp)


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
