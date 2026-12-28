import sqlite3
from ..utils.documents import DocumentError


def reserve(path, mode, cap, key, pages):
    # Keep uncertain charges reserved across timeouts, crashes and concurrent workers.
    db = sqlite3.connect(path, timeout=2)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS ocr (mode TEXT, ref TEXT, pages INTEGER, "
                       "state TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(mode,ref))")
            if db.execute("SELECT 1 FROM ocr WHERE mode=? AND ref=?", (mode, key)).fetchone():
                raise DocumentError("Request already reserved.", 409, "duplicate")
            used, pending = db.execute("SELECT coalesce(sum(pages),0), sum(state!='verified') "
                                       "FROM ocr WHERE mode=?", (mode,)).fetchone()
            if mode == "trial" and pending:
                raise DocumentError("Check prior trial usage.", 409, "reconcile")
            if used + pages > cap:
                raise DocumentError("Page budget exhausted.", 429, "budget")
            db.execute("INSERT INTO ocr(mode,ref,pages,state) VALUES (?,?,?,'reserved')",
                       (mode, key, pages))
    finally:
        db.close()


def verify_charge(path, mode, key):
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("UPDATE ocr SET state='verified' WHERE mode=? AND ref=?", (mode, key))
    finally:
        db.close()
