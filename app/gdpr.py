"""Data-subject rights and retention. Plain code: the model can't run any of it."""
import calendar
from datetime import timedelta

from .store import now


def one_month_after(day):
    y, m = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return day.replace(year=y, month=m, day=min(day.day, calendar.monthrange(y, m)[1]))


def open_request(store, customer_id, kind):
    """Log an access or erasure request. Asking twice returns the open one."""
    if kind not in ("access", "erasure"):
        raise ValueError(kind)
    found = store.one(
        "SELECT * FROM privacy_requests WHERE customer_id=? AND kind=? AND status!='done'", customer_id, kind)
    if found:
        return found
    today = now().date()
    cur = store.run(
        "INSERT INTO privacy_requests(customer_id,kind,status,opened_at,due_on) VALUES(?,?,?,?,?)",
        customer_id, kind, "open", now().isoformat(), one_month_after(today).isoformat())
    store.audit(customer_id, "request_opened", f"{kind} #{cur.lastrowid}")
    return store.one("SELECT * FROM privacy_requests WHERE id=?", cur.lastrowid)


def withdraw_marketing(store, customer_id):
    store.run("UPDATE customers SET marketing=0 WHERE id=?", customer_id)
    store.audit(customer_id, "marketing_withdrawn")


def export(store, customer_id):
    """Everything held on one customer, ready to save as JSON."""
    return {
        "profile": store.one("SELECT * FROM customers WHERE id=?", customer_id),
        # courier_note can describe other people, so a person reviews it first.
        "orders": store.rows(
            "SELECT id,ordered_on,item,total_pence,status,delivery_address,"
            "courier_note IS NOT NULL AS has_note_for_review FROM orders WHERE customer_id=?", customer_id),
        "messages": store.rows(
            "SELECT m.role,m.text,m.at FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "WHERE c.customer_id=? ORDER BY m.at", customer_id),
        "privacy_requests": store.rows(
            "SELECT id,kind,status,opened_at,due_on FROM privacy_requests WHERE customer_id=?", customer_id),
        "audit": store.rows("SELECT at,event,detail FROM audit WHERE customer_ref=?", store.ref(customer_id)),
    }


def _delete_conversations(store, backend, conversations):
    """Delete the Foundry copy first, so a failure leaves the ID to retry with."""
    failed = 0
    for c in conversations:
        try:
            backend.delete(c["id"])
        except Exception as e:
            failed += 1
            store.audit(c["customer_id"], "remote_delete_failed", type(e).__name__)
            continue
        with store.db:
            store.db.execute("DELETE FROM messages WHERE conversation_id=?", (c["id"],))
            store.db.execute("DELETE FROM conversations WHERE id=?", (c["id"],))
    return failed


def fulfil(store, backend, request_id):
    """Run a request after staff have checked identity and exemptions."""
    req = store.one("SELECT * FROM privacy_requests WHERE id=?", request_id)
    if not req:
        raise LookupError(f"No privacy request #{request_id}")
    if req["status"] == "done":
        return {"status": "done", "note": "already completed"}
    cid = req["customer_id"]

    if req["kind"] == "access":
        store.run("UPDATE privacy_requests SET status='done' WHERE id=?", request_id)
        store.audit(cid, "access_fulfilled", f"#{request_id}")
        return {"status": "done", "data": export(store, cid)}

    failed = _delete_conversations(store, backend, store.rows("SELECT * FROM conversations WHERE customer_id=?", cid))
    if failed:
        store.run("UPDATE privacy_requests SET status='retry' WHERE id=?", request_id)
        return {"status": "retry", "undeleted_conversations": failed}
    with store.db:
        # Sales figures stay for accounts, cut loose from the person. Check your
        # own tax rules: you may have to keep more than this, for a fixed time.
        store.db.execute(
            "UPDATE orders SET customer_id=NULL,delivery_address=NULL,courier_note=NULL WHERE customer_id=?", (cid,))
        store.db.execute("DELETE FROM customers WHERE id=?", (cid,))
        # Every request by this customer, not only this one, held their ID.
        store.db.execute(
            "UPDATE privacy_requests SET status='done',customer_id=? WHERE customer_id=?", (store.ref(cid), cid))
    store.audit(cid, "erasure_fulfilled", f"#{request_id}")
    return {"status": "done"}


def purge_old(store, backend, days):
    """Storage limitation: delete chats older than `days`. Run it daily."""
    cutoff = (now() - timedelta(days=days)).isoformat()
    old = store.rows("SELECT * FROM conversations WHERE started_at<?", cutoff)
    failed = _delete_conversations(store, backend, old)
    return {"deleted": len(old) - failed, "failed": failed}
