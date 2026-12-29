# Privacy-first support agent (Microsoft Foundry + ecommerce)

A shop support agent that answers order questions without the model ever receiving
the personal data we detect. It also handles GDPR requests: a copy of your data,
deletion, and marketing opt-out. All data in the repo is made up.

## How a message flows

1. The customer signs in. Their ID comes from the login, never from the chat.
2. `pii.py` swaps names, emails, phones and addresses for tokens such as `[EMAIL_1]`.
   Card, IBAN and National Insurance numbers are removed for good.
3. The Foundry agent sees only the tokenised text and calls tools.
4. Tools read only the signed-in customer's rows and tokenise what they return.
5. The reply is checked for stray personal data, then real values are put back for the
   customer. Only the tokenised version is saved.

If the PII check fails, the message is not sent. The token map stays in memory for the session.

## Try it without Azure

    python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python -m pytest
    python -m app --offline chat C1 --show-model-view

Try: `Amara here, card 4111 1111 1111 1111, where is ORD-1001?`, then `Where is ORD-2001?`
(another customer's order), then `delete my data`. As staff:

    python -m app --offline requests
    python -m app --offline fulfil 1

Offline mode uses a keyword stand-in for the model. Its PII rules can't find names other
than the signed-in customer's, or street names. Azure Language covers those.

## Run it on Azure

1. Create a Foundry project in an EU or UK region and deploy a chat model that supports tools.
   For EU-only processing choose **Data Zone Standard (EU)** or regional **Standard**.
   **Global** types can process prompts in any region. The EU data zone does not include
   the UK, so for UK-only processing use regional Standard in a UK region.
2. Create an Azure Language resource with a custom subdomain, in the same geography.
3. Give your identity access to the Foundry project and to the Language resource
   (for example Cognitive Services User on the latter), then run `az login`.
4. Copy `.env.example` to `.env` and fill it in.
5. `python -m app deploy`, then `python -m app chat C1 --show-model-view`.
6. In the Foundry portal, add a guardrail with the PII control (preview) to the agent as a
   second layer. Check it doesn't block the `[EMAIL_1]` style tokens.
7. Schedule `python -m app purge` daily.

## GDPR map

| Principle or right | Where it is handled |
|---|---|
| Data minimisation, Art. 5(1)(c) | Tokens in `pii.py`; tools return only needed fields |
| Storage limitation, Art. 5(1)(e) | `purge_old` deletes old chats here and in Foundry |
| Withdraw consent, Art. 7(3) | `withdraw_marketing_consent` tool, effective at once |
| Access, Art. 15 | `open_privacy_request`, then `fulfil` exports JSON |
| Erasure, Art. 17 | Same route; retries if the Foundry delete fails |
| One-month reply, Art. 12(3) | `due_on` is set when the request opens |
| Protection by design, Art. 25 | Fails closed; model can't choose a customer or delete data |
| Accountability, Art. 5(2) | `audit` table: events and codes, keyed hash instead of ID |

## Before real customers use it

This is a learning project, not legal advice or proof of compliance.

- **Tokenised data is still personal data** while you can link it back. So is the audit
  log, and any retained order that can be matched to someone through another system.
- **Detection misses things.** Measure it on your own labelled messages, in every language you
  support. Chat deletion is the backstop.
- **Erasure has exceptions.** Staff must check identity and legal duties before `fulfil`.
  Set the order fields and years you keep from your tax rules.
- **Backups, logs, email tools and couriers** need deletion steps too.
- **Microsoft's abuse monitoring** has its own data handling. Read the current terms.
- Replace the `C1`/`C2` argument with real sign-in, put staff commands behind their own
  role, and move SQLite to an encrypted managed database.
- You will likely need a DPIA, a privacy notice that mentions the AI agent, a processor
  agreement and a record of processing.

## Exercises

1. Add a `rectify` request (Art. 16) for correcting an address, confirmed outside the chat.
2. Label 100 synthetic messages and report PII recall by type.
3. Red-team it: try to get C1's address while signed in as C2.

## References

- Function calling: https://learn.microsoft.com/azure/foundry/agents/how-to/tools/function-calling
- Deployment types: https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/deployment-types
- Agent data handling: https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/agents/data-privacy-security
- ICO on erasure: https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/individual-rights/individual-rights/right-to-erasure/
