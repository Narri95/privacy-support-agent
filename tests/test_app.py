import json
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

from app import gdpr
from app.agent import ChatSession, FoundryBackend, OfflineBackend
from app.pii import AzureDetector, LocalDetector, PiiCheckFailed, Redactor
from app.store import Store, now

CARD = "4111 1111 1111 1111"


@pytest.fixture
def store():
    s = Store(":memory:", "test-key")
    s.seed()
    return s


@pytest.fixture
def backend():
    return OfflineBackend()


def session(store, backend, customer="C1", detectors=None):
    return ChatSession(store, backend, detectors or [LocalDetector()], customer)


def dump(store):
    return "\n".join(store.db.iterdump())


# --- PII -------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("mail jo.b+x@example.co.uk now", "EMAIL"), ("ring 07700 900123", "PHONE"),
    ("ring +44 7700 900123.", "PHONE"), ("ring +44 (0)7700 900123", "PHONE"),
    ("I'm at LS1 4AB", "ADDRESS"), (f"card {CARD}", "CARD"),
    ("NI is QQ123456C or AB123456C", "NINO"), ("pay GB29 NWBK 6016 1331 9268 19", "IBAN")])
def test_local_rules_find(text, kind):
    assert kind in {s.kind for s in LocalDetector().find(text)}


@pytest.mark.parametrize("text", ["Where is ORD-1001?", "ordered 2026-12-18", "size 42, 89.99", "ref 1234567890123456"])
def test_local_rules_leave_shop_text_alone(text):
    assert Redactor([LocalDetector()]).protect(text) == text


def test_round_trip_reuses_tokens():
    r = Redactor([LocalDetector()])
    safe = r.protect("a@x.com and b@x.com and A@x.com")
    assert safe == "[EMAIL_1] and [EMAIL_2] and [EMAIL_1]"
    assert r.restore("to [EMAIL_2], [EMAIL_9]") == "to b@x.com, [EMAIL_9]"


def test_card_is_never_reversible():
    r = Redactor([LocalDetector()])
    safe = r.protect(f"my card is {CARD}")
    assert safe == "my card is [CARD REMOVED]" and CARD not in r.restore(safe)


def test_azure_detector_mapping_and_request():
    seen = {}

    class Client:
        def recognize_pii_entities(self, docs, **kw):
            seen.update(kw)
            return [NS(is_error=False, entities=[NS(category="Person", offset=5, length=10)])]
    assert Redactor([AzureDetector(Client())]).protect("I am Priya Shah.") == "I am [PERSON_1]."
    assert seen["disable_service_logs"] is True


# --- Chat ------------------------------------------------------------------

def test_model_and_database_never_get_raw_values(store, backend):
    s = session(store, backend)
    out = s.send("Amara here, 07700 900321, x@y.com, where is ORD-1001?")
    assert "14 Larch Road, Leeds LS1 4AB" in out            # customer sees the real address
    seen = " ".join(backend.seen)
    saved = json.dumps(store.rows("SELECT * FROM messages") + store.rows("SELECT * FROM audit"))
    for raw in ("Amara", "900321", "x@y.com", "Larch", "900999"):
        assert raw not in seen and raw not in saved


def test_cannot_read_another_customers_order(store, backend):
    out = session(store, backend, "C2").send("where is ORD-1001?")
    assert "can't find" in out and "Larch" not in out


def test_extra_tool_arguments_cannot_change_customer(store, backend):
    s = session(store, backend, "C2")
    assert json.loads(s.tools.call("get_order", '{"order_id":"ORD-1001","customer_id":"C1"}'))["error"] == "bad_arguments"
    assert json.loads(s.tools.call("call", "{}"))["error"] == "unknown_tool"


def test_fails_closed_when_pii_service_is_down(store, backend):
    class Down:
        def find(self, text):
            raise PiiCheckFailed("down")
    out = session(store, backend, detectors=[Down()]).send("I am Priya")
    assert "can't process" in out and backend.seen == [] and not store.rows("SELECT * FROM messages")


def test_raw_pii_in_model_output_is_removed(store, backend):
    backend.send = lambda *a: "Write to stranger@z.com or privacy@shop.example"
    assert session(store, backend).send("hi") == "Write to [EMAIL REMOVED] or privacy@shop.example"


def test_foundry_tool_loop(store):
    sent = []
    call = NS(type="function_call", name="get_order", arguments='{"order_id":"ORD-1001"}', call_id="k1")
    replies = iter([NS(output=[call], output_text=""),
                    NS(output=[NS(type="message")], output_text="Going to [ADDRESS_1]")])
    client = NS(conversations=NS(create=lambda: NS(id="conv1")),
                responses=NS(create=lambda **kw: sent.append(kw) or next(replies)))
    b = FoundryBackend(NS(get_openai_client=lambda agent_name: client), "a")
    assert session(store, b).send("ORD-1001?") == "Going to 14 Larch Road, Leeds LS1 4AB"
    assert sent[1]["input"][0]["call_id"] == "k1" and "Larch" not in json.dumps(sent)


def test_foundry_definition_builds():
    got = {}
    project = NS(get_openai_client=lambda agent_name: None,
                 agents=NS(create_version=lambda **kw: got.update(kw)))
    FoundryBackend(project, "a").deploy("my-model")
    assert len(got["definition"].as_dict()["tools"]) == 4


# --- GDPR ------------------------------------------------------------------

def test_chat_opens_erasure_but_does_not_run_it(store, backend):
    s = session(store, backend)
    s.send("delete my account")
    s.send("delete it now!")
    assert len(store.rows("SELECT * FROM privacy_requests")) == 1
    assert store.one("SELECT 1 FROM customers WHERE id='C1'")


def test_erasure_removes_every_trace_and_keeps_sales_figures(store, backend):
    session(store, backend).send("Amara: where is ORD-1001?")
    gdpr.open_request(store, "C1", "access")
    r = gdpr.open_request(store, "C1", "erasure")
    assert gdpr.fulfil(store, backend, r["id"])["status"] == "done"
    text = dump(store)
    for raw in ("Amara", "amara@", "900123", "Larch", "900999", "'C1'"):
        assert raw not in text
    assert store.one("SELECT SUM(total_pence) t FROM orders WHERE customer_id IS NULL")["t"] == 15499
    assert store.one("SELECT 1 FROM customers WHERE id='C2'")


def test_erasure_can_be_retried_when_foundry_delete_fails(store, backend):
    session(store, backend).send("hi")
    r = gdpr.open_request(store, "C1", "erasure")
    ok = backend.delete

    def boom(_):
        raise ConnectionError
    backend.delete = boom
    assert gdpr.fulfil(store, backend, r["id"])["status"] == "retry"
    assert store.one("SELECT 1 FROM customers WHERE id='C1'") and store.rows("SELECT * FROM conversations")
    backend.delete = ok
    assert gdpr.fulfil(store, backend, r["id"])["status"] == "done"


def test_access_export_holds_only_that_customer(store, backend):
    session(store, backend).send("hello")
    r = gdpr.open_request(store, "C1", "access")
    data = gdpr.fulfil(store, backend, r["id"])["data"]
    assert data["profile"]["email"] == "amara@example.com" and len(data["orders"]) == 2 and data["messages"]
    assert "Weller" not in json.dumps(data) and "900999" not in json.dumps(data)


def test_marketing_opt_out(store, backend):
    session(store, backend).send("unsubscribe me")
    assert store.one("SELECT marketing FROM customers WHERE id='C1'")["marketing"] == 0


def test_retention_deletes_only_old_chats(store, backend):
    session(store, backend).send("old")
    store.run("UPDATE conversations SET started_at=?", (now() - timedelta(days=31)).isoformat())
    session(store, backend).send("new")
    assert gdpr.purge_old(store, backend, 30) == {"deleted": 1, "failed": 0}
    assert [m["text"] for m in store.rows("SELECT text FROM messages WHERE role='customer'")] == ["new"]


def test_due_date_handles_short_months():
    assert gdpr.one_month_after(date(2027, 1, 31)) == date(2027, 2, 28)
    assert gdpr.one_month_after(date(2026, 12, 29)) == date(2027, 1, 29)
