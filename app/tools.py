"""What the agent may do. No tool takes a customer ID: that comes from login."""
import json

from . import gdpr


def _schema(name, description, **props):
    return {"name": name, "description": description, "strict": True, "parameters": {
        "type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


SCHEMAS = [
    _schema("list_orders", "List the signed-in customer's orders."),
    _schema("get_order", "Status and delivery address of one of the customer's orders.",
            order_id={"type": "string", "description": "For example ORD-1001"}),
    _schema("withdraw_marketing_consent", "Stop marketing messages. Use when the customer asks to opt out."),
    _schema("open_privacy_request",
            "Log a request for a copy of the customer's data (access) or its deletion (erasure). "
            "This only opens the request. Staff complete it.",
            kind={"type": "string", "enum": ["access", "erasure"]}),
]


class Tools:
    def __init__(self, store, customer_id, redactor):
        self.store, self.customer_id, self.redactor = store, customer_id, redactor

    def call(self, name, arguments):
        """Run a tool the model asked for and return JSON that is safe to send."""
        if name not in {s["name"] for s in SCHEMAS}:
            return json.dumps({"error": "unknown_tool"})
        try:
            args = json.loads(arguments or "{}")
            result = getattr(self, name)(**args)
        except (TypeError, ValueError):
            result = {"error": "bad_arguments"}
        self.store.audit(self.customer_id, "tool_call", name)
        return json.dumps(result)

    def list_orders(self):
        return {"orders": self.store.rows(
            "SELECT id,ordered_on,item,status FROM orders WHERE customer_id=? ORDER BY ordered_on DESC",
            self.customer_id)}

    def get_order(self, order_id):
        o = self.store.one(
            "SELECT * FROM orders WHERE id=? AND customer_id=?", str(order_id).upper(), self.customer_id)
        if not o:
            # Same answer for "doesn't exist" and "someone else's".
            return {"error": "order_not_found"}
        out = {k: o[k] for k in ("id", "ordered_on", "item", "status")}
        out["total_gbp"] = f"{o['total_pence'] / 100:.2f}"
        out["delivery_address"] = self.redactor.token("ADDRESS", o["delivery_address"])
        if o["courier_note"]:
            out["courier_note"] = self.redactor.remove(o["courier_note"])
        return out

    def withdraw_marketing_consent(self):
        gdpr.withdraw_marketing(self.store, self.customer_id)
        return {"marketing": "off"}

    def open_privacy_request(self, kind):
        r = gdpr.open_request(self.store, self.customer_id, kind)
        return {"request_id": r["id"], "kind": r["kind"], "status": r["status"], "reply_due_by": r["due_on"]}
