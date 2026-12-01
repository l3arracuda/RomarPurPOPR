"""เว็บแอปรายงานจัดซื้อ

    python -m app          แล้วเปิด http://127.0.0.1:8080

อ่านจากคลังข้อมูลในเครื่อง (data/purchase.sqlite) เท่านั้น ไม่ต่อ ERP โดยตรง
ถ้าต้องการข้อมูลล่าสุดให้กดปุ่มอัปเดตในหน้าเว็บ หรือรัน python -m etl sync
"""
from __future__ import annotations

import datetime as dt
import io
import os
import re
import threading
import time
from urllib.parse import quote

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from etl import config, sync
from . import export, queries

app = FastAPI(title="รายงานจัดซื้อ ROMAR", docs_url=None, redoc_url=None)
STATIC = config.ROOT / "app" / "static"
_sync_lock = threading.Lock()
_sync_state: dict = {"running": False, "last": None, "error": None, "stamp": 0}

SYNC_MINUTES = int(os.getenv("SYNC_INTERVAL_MINUTES", "15"))


def _do_sync() -> bool:
    """ดึงข้อมูลหนึ่งรอบ คืน False ถ้ามีรอบอื่นทำอยู่

    ล็อกไว้ไม่ให้ยิงซ้อนกัน เพราะปลายทางคือเครื่อง ERP ที่บอบบาง
    ต่อให้มีคนกดปุ่มพร้อมกันสิบคน ก็จะมีแค่รอบเดียวที่วิ่งจริง
    """
    if not _sync_lock.acquire(blocking=False):
        return False
    _sync_state.update(running=True, error=None)
    try:
        sync.run()
        _sync_state["last"] = dt.datetime.now().strftime("%d/%m/%Y %H:%M")
        _sync_state["stamp"] = int(time.time())
    except Exception as exc:                          # noqa: BLE001
        _sync_state["error"] = str(exc)
    finally:
        _sync_state["running"] = False
        _sync_lock.release()
    return True


def _scheduler() -> None:
    """ดึงข้อมูลหนึ่งรอบตอนเปิดแอป แล้ววนทุก SYNC_INTERVAL_MINUTES นาที"""
    _do_sync()
    while True:
        time.sleep(SYNC_MINUTES * 60)
        _do_sync()


@app.on_event("startup")
def _start_scheduler() -> None:
    threading.Thread(target=_scheduler, daemon=True).start()
    print(f"ตั้งเวลาดึงข้อมูลอัตโนมัติทุก {SYNC_MINUTES} นาที")


@app.get("/")
def index():
    """ส่งหน้าเว็บพร้อมติดหมายเลขรุ่นให้ไฟล์ css/js

    ถ้าไม่ทำแบบนี้ เบราว์เซอร์จะใช้ไฟล์เก่าที่แคชไว้หลังอัปเดตโค้ด
    ผู้ใช้จะเห็นหน้าเดิมและนึกว่าของใหม่ยังไม่มา ต้องสั่ง hard refresh เอง
    """
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    ver = int(max((STATIC / f).stat().st_mtime for f in ("app.js", "style.css")))
    html = html.replace("/static/app.js", f"/static/app.js?v={ver}")
    html = html.replace("/static/style.css", f"/static/style.css?v={ver}")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/api/meta")
def meta():
    return {
        "range": queries.data_range(),
        "open_bounds": queries.open_bounds(),
        "suppliers": queries.suppliers(),
        "buyers": queries.buyers(),
        "today": dt.date.today().isoformat(),
        "sync": {**_sync_state, "every_minutes": SYNC_MINUTES},
    }


@app.get("/api/summary")
def summary(date_from: str = Query(...), date_to: str = Query(...)):
    return queries.summary(date_from, date_to)


@app.get("/api/monthly")
def monthly(months: int = 12):
    return queries.monthly(months)


@app.get("/api/receipts")
def receipts(date_from: str = Query(...), date_to: str = Query(...),
             supplier: str = "", buyer: str = "", q: str = ""):
    return queries.receipts(date_from, date_to, supplier, buyer, q)


@app.get("/api/open")
def open_po(supplier: str = "", buyer: str = "", q: str = "",
            overdue_only: bool = False, kind: str = "ใบสั่งซื้อ",
            date_from: str = "", date_to: str = "", basis: str = ""):
    args = (supplier, buyer, q, overdue_only, kind, date_from, date_to, basis)
    return {
        "rows": queries.open_docs(*args),
        "total": queries.open_total(kind),
        "summary": queries.open_summary(*args),
    }


@app.get("/api/receipts/docs")
def receipt_docs(date_from: str = Query(...), date_to: str = Query(...),
                 supplier: str = "", buyer: str = "", q: str = ""):
    return queries.rcv_docs(date_from, date_to, supplier, buyer, q)


@app.get("/api/receipts/detail")
def receipt_detail(rcvno: str = Query(...)):
    return queries.rcv_doc_detail(rcvno)


@app.get("/api/po")
def po_docs(date_from: str = Query(...), date_to: str = Query(...),
            supplier: str = "", buyer: str = "", q: str = "",
            sort: str = "lastrcv", only_open: bool = False,
            kind: str = "ใบสั่งซื้อ"):
    return queries.po_docs(date_from, date_to, supplier, buyer, q, sort, only_open, kind)


@app.get("/api/po/detail")
def po_detail(pono: str = Query(...)):
    return queries.po_detail(pono)


# ปลายทางของปุ่มดาวน์โหลด — ต้องรับตัวกรองครบชุดเดียวกับที่หน้าจอใช้
# FastAPI ทิ้งพารามิเตอร์ที่ไม่ได้ประกาศไว้เงียบ ๆ ไม่ฟ้อง error ดังนั้นถ้าลืม
# ประกาศตัวไหน ตัวกรองนั้นจะหายไปจากไฟล์โดยที่ผู้ใช้ไม่มีทางสังเกตเห็น
@app.get("/api/export/r1")
def export_r1(date_from: str = Query(...), date_to: str = Query(...),
              supplier: str = "", buyer: str = "", q: str = ""):
    return _send(export.r1(date_from, date_to, supplier, buyer, q))


@app.get("/api/export/r2")
def export_r2(supplier: str = "", buyer: str = "", q: str = "",
              overdue_only: bool = False, kind: str = "ใบสั่งซื้อ",
              date_from: str = "", date_to: str = "", basis: str = ""):
    return _send(export.r2(supplier, buyer, q, overdue_only, kind,
                           date_from, date_to, basis))


@app.get("/api/export/r3")
def export_r3(date_from: str = Query(...), date_to: str = Query(...),
              supplier: str = "", buyer: str = "", q: str = "",
              sort: str = "lastrcv", only_open: bool = False,
              kind: str = "ใบสั่งซื้อ"):
    return _send(export.r3(date_from, date_to, supplier, buyer, q,
                           sort, only_open, kind))


def _send(path):
    """ส่งไฟล์ Excel กลับไปให้เบราว์เซอร์

    ชื่อไฟล์เป็นภาษาไทย ซึ่งใส่ลง HTTP header ตรง ๆ ไม่ได้เพราะ header รองรับแค่
    latin-1 จึงต้องส่งสองแบบคู่กันตาม RFC 5987 คือชื่อสำรองที่เป็น ASCII ล้วน
    สำหรับเบราว์เซอร์เก่า และ filename* ที่เข้ารหัส UTF-8 สำหรับเบราว์เซอร์ปัจจุบัน
    """
    data = path.read_bytes()
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", path.name).strip("_") or "report.xlsx"
    disposition = (
        f'attachment; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(path.name)}"
    )
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disposition},
    )


@app.post("/api/sync")
def do_sync():
    """ดึงข้อมูลใหม่จาก ERP — ทำทีละคนเท่านั้น กันไม่ให้ยิงซ้อนใส่เครื่อง production"""
    if _sync_state["running"]:
        return JSONResponse({"ok": False, "msg": "กำลังอัปเดตอยู่ กรุณารอสักครู่"}, 409)
    threading.Thread(target=_do_sync, daemon=True).start()
    return {"ok": True, "msg": "เริ่มอัปเดตข้อมูลแล้ว ใช้เวลาประมาณ 20 วินาที"}


app.mount("/static", StaticFiles(directory=STATIC), name="static")
