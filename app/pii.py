"""Detect personal data and swap it for tokens before the model sees it."""
import re
from dataclasses import dataclass

TOKEN = re.compile(r"\[[A-Z]+_\d+\]")
MAX_CHARS = 5000  # Azure Language's synchronous limit is 5,120 characters

# Payment and government identifiers. The agent never needs them, so they are
# removed for good instead of being swapped for a reversible token.
NEVER_KEEP = {"CARD", "IBAN", "NINO"}


class PiiCheckFailed(RuntimeError):
    """Raised when text can't be checked. Callers must not send that text on."""


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str


def _luhn(text):
    digits = [int(c) for c in text if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


class LocalDetector:
    """Rules for formats with a fixed shape. It cannot find names or streets."""

    RULES = [
        ("CARD", re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)"), _luhn),
        ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"), None),
        ("NINO", re.compile(r"\b[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b", re.I), None),
        ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), None),
        ("PHONE", re.compile(r"(?<![\w-])(?:\+\d{1,3}[ -]?(?:\(0\)[ -]?)?|0)\d(?:[ -]?\d){7,10}(?!\w)"), None),
        ("ADDRESS", re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}\b", re.I), None),  # UK postcode
    ]

    def find(self, text):
        return [
            Span(m.start(), m.end(), kind)
            for kind, rx, check in self.RULES
            for m in rx.finditer(text)
            if check is None or check(m.group())
        ]


class AzureDetector:
    """Azure Language PII detection. Adds names, streets and more languages."""

    KINDS = {
        "Person": "PERSON",
        "PhoneNumber": "PHONE",
        "Email": "EMAIL",
        "Address": "ADDRESS",
        "IPAddress": "IP",
        "CreditCardNumber": "CARD",
        "InternationalBankingAccountNumber": "IBAN",
        "UKNationalInsuranceNumber": "NINO",
    }

    def __init__(self, client, language="en"):
        self.client, self.language = client, language

    def find(self, text):
        try:
            # disable_service_logs asks the service not to keep the input text.
            doc = self.client.recognize_pii_entities(
                [text],
                language=self.language,
                categories_filter=list(self.KINDS),
                disable_service_logs=True,
            )[0]
        except Exception as e:
            raise PiiCheckFailed(f"PII service call failed: {type(e).__name__}") from e
        if doc.is_error:
            raise PiiCheckFailed(f"PII service rejected the text: {doc.error.code}")
        return [
            Span(e.offset, e.offset + e.length, self.KINDS[str(getattr(e.category, "value", e.category))])
            for e in doc.entities
            if str(getattr(e.category, "value", e.category)) in self.KINDS
        ]


def merge(spans, text):
    """Join overlapping spans; ignore any that touch a token we already placed."""
    tokens = [m.span() for m in TOKEN.finditer(text)]
    spans = [s for s in spans if not any(s.start < e and b < s.end for b, e in tokens)]
    out = []
    for s in sorted(spans, key=lambda s: (s.start, -s.end)):
        if out and s.start < out[-1].end:
            prev = out[-1]
            # If either is a never-keep type, the joined span must be too.
            kind = s.kind if s.kind in NEVER_KEEP and prev.kind not in NEVER_KEEP else prev.kind
            out[-1] = Span(prev.start, max(prev.end, s.end), kind)
        else:
            out.append(s)
    return out


class Redactor:
    """One per chat session. The token map lives in memory and is never saved."""

    def __init__(self, detectors, keep=()):
        self.detectors = detectors
        self.keep = {k.lower() for k in keep}  # e.g. the shop's own support address
        self._by_value, self._by_token, self._count = {}, {}, {}

    def _spans(self, text):
        if len(text) > MAX_CHARS:
            raise PiiCheckFailed(f"Text is over {MAX_CHARS} characters")
        if not text.strip():
            return []
        found = [s for d in self.detectors for s in d.find(text)]
        return [s for s in merge(found, text) if text[s.start:s.end].lower() not in self.keep]

    def token(self, kind, value):
        """Token for a value we already know is personal, such as a DB field."""
        if kind in NEVER_KEEP:
            return f"[{kind} REMOVED]"
        key = (kind, value.casefold())
        if key not in self._by_value:
            self._count[kind] = self._count.get(kind, 0) + 1
            tok = f"[{kind}_{self._count[kind]}]"
            self._by_value[key], self._by_token[tok] = tok, value
        return self._by_value[key]

    def _replace(self, text, make):
        for s in reversed(self._spans(text)):
            text = text[: s.start] + make(s.kind, text[s.start:s.end]) + text[s.end:]
        return text

    def protect(self, text):
        """Swap personal data for tokens that restore() can reverse."""
        return self._replace(text, self.token)

    def remove(self, text):
        """Strip personal data for good: third-party notes, model output."""
        return self._replace(text, lambda kind, _: f"[{kind} REMOVED]")

    def restore(self, text):
        """Put real values back. Only for text shown to the signed-in customer."""
        return TOKEN.sub(lambda m: self._by_token.get(m.group(), m.group()), text)
