"""Command line. Run `python -m app --help`."""
import argparse
import json
import os

from . import gdpr
from .agent import ChatSession, FoundryBackend, OfflineBackend
from .pii import AzureDetector, LocalDetector
from .store import Store


def need(name):
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Set {name} in .env, or add --offline")
    return value


def main():
    p = argparse.ArgumentParser(prog="python -m app")
    p.add_argument("--offline", action="store_true", help="no Azure: keyword agent and local PII rules")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("deploy", help="publish the agent to Foundry")
    chat = sub.add_parser("chat", help="chat as a customer (stands in for a real login)")
    chat.add_argument("customer", choices=["C1", "C2"])
    chat.add_argument("--show-model-view", action="store_true", help="also print what the model receives")
    sub.add_parser("requests", help="staff: list privacy requests")
    f = sub.add_parser("fulfil", help="staff: complete a request after checks")
    f.add_argument("id", type=int)
    sub.add_parser("purge", help="delete chats past RETENTION_DAYS")
    a = p.parse_args()

    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    if a.offline:
        backend, detectors, key = OfflineBackend(), [LocalDetector()], "offline-demo-key"
        path = "data/offline.db"  # kept apart so real chat IDs are never "deleted" offline
    else:
        from azure.ai.projects import AIProjectClient
        from azure.ai.textanalytics import TextAnalyticsClient
        from azure.identity import DefaultAzureCredential
        key, cred = need("AUDIT_KEY"), DefaultAzureCredential()
        if key == "change-me":
            raise SystemExit("Set AUDIT_KEY in .env to a long random string")
        project = AIProjectClient(endpoint=need("FOUNDRY_PROJECT_ENDPOINT"), credential=cred)
        backend = FoundryBackend(project, os.getenv("AGENT_NAME") or "shop-privacy-agent")
        path = os.getenv("DB_PATH") or "data/shop.db"

    if a.cmd == "deploy":
        if a.offline:
            raise SystemExit("deploy needs Azure")
        v = backend.deploy(need("FOUNDRY_MODEL_DEPLOYMENT_NAME"))
        print(f"Published {v.name} version {v.version}")
        return

    store = Store(path, key)
    store.seed()
    if a.cmd == "chat":
        if not a.offline:
            detectors = [LocalDetector(), AzureDetector(TextAnalyticsClient(need("LANGUAGE_ENDPOINT"), cred))]
        session = ChatSession(store, backend, detectors, a.customer)
        print("Type a message, or an empty line to quit.")
        while text := input("you> ").strip():
            answer = session.send(text)
            if a.show_model_view and session.conversation_id:
                last = store.one("SELECT text FROM messages WHERE conversation_id=? AND role='customer' "
                                 "ORDER BY rowid DESC", session.conversation_id)
                print(f"  model sees> {last['text']}")
            print(f"agent> {answer}")
    elif a.cmd == "requests":
        for r in store.rows("SELECT * FROM privacy_requests ORDER BY due_on"):
            print(f"#{r['id']} {r['kind']:8} {r['status']:6} due {r['due_on']}  customer {r['customer_id']}")
    elif a.cmd == "fulfil":
        try:
            print(json.dumps(gdpr.fulfil(store, backend, a.id), indent=2))
        except LookupError as e:
            raise SystemExit(str(e))
    elif a.cmd == "purge":
        print(gdpr.purge_old(store, backend, int(os.getenv("RETENTION_DAYS") or 30)))


if __name__ == "__main__":
    main()
