"""Optional PII redaction for spans, applied before export.

``RedactingSpanProcessor`` wraps another span processor (usually a ``BatchSpanProcessor``). On
``on_end`` it hands the delegate a *redacted copy* of the finished span, so the exporter, and
anything downstream of it, never sees the original text. The live span is not modified.

This is a safety net, not a guarantee. Keelgate's own spans carry no prompts, arguments or tool
output unless content capture is switched on; redaction exists for that opt-in, and for
application spans that share the same provider. Pattern matching misses things (names, free-text
addresses), so treat it as defence in depth and keep content capture off in production.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.trace import Link, Status

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from opentelemetry.context import Context
    from opentelemetry.sdk.trace import Span

REDACTED: Final = "[REDACTED]"


def _luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if flip:
            n *= 2
            if n > 9:  # noqa: PLR2004 - the Luhn rule
                n -= 9
        total += n
        flip = not flip
    return total % 10 == 0


_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

# (name, pattern). Every pattern is applied, in order, to the output of the one before. A new
# pattern goes last: run earlier, it could cut up a longer secret that a later one would have
# redacted whole. Repeats have a lower bound only, so that a longer key leaves no tail.
DEFAULT_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("email", _EMAIL),
    ("ssn", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    (
        "phone",
        re.compile(r"(?<![\w.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)"),
    ),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")),
    ("api_key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt", _JWT),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    # No closing \b: a key may end in "-". These start with a fixed prefix, and a long run
    # either matches whole or is nearly over, so ``sub`` stays linear on them.
    ("google_api_key", re.compile(r"\bAIza[A-Za-z0-9_-]{35,}")),
    ("hugging_face_token", re.compile(r"\bhf_[A-Za-z0-9]{34,}")),
)

# ``sub`` tries a pattern at every position. An email or a JWT starts with a run of unlimited
# length, so on a long run with no match every position scans to the end of it again, which is
# quadratic. Span text can be hostile and is redacted on the thread that ends the span, so these
# two are searched one run at a time instead. They find exactly the matches ``sub`` would, because
# within one run the leftmost possible start decides for all the later ones. No repeat is capped:
# a secret of any length still matches whole.

_EMAIL_RUN = re.compile(r"[A-Za-z0-9._%+-]++")  # what can come before the "@"
_JWT_RUN = re.compile(r"[A-Za-z0-9_-]++")  # one dot-free piece of a token
_JWT_START = re.compile(r"\beyJ")


def _email_matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    if "@" not in text:
        return
    position = 0
    while run := _EMAIL_RUN.search(text, position):
        position = run.end()
        # Every start in the run needs this same "@" and the same text after it. The leftmost
        # has the longest local part, so if it fails the others do too.
        if text.startswith("@", position) and (found := pattern.match(text, run.start())):
            yield found
            position = found.end()  # may be inside a run: the next address can start there


def _jwt_matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    if "eyJ" not in text:
        return
    position = 0
    while run := _JWT_RUN.search(text, position):
        position = run.end()
        if not text.startswith(".", position):
            continue  # the first part of a token ends at a dot
        # Every "eyJ" in the run is followed by the same dot and the same rest of the text. The
        # leftmost has the longest first part, so if it fails the others do too.
        start = _JWT_START.search(text, run.start(), position)
        if start and (found := pattern.match(text, start.start())):
            yield found
            position = found.end()


_LINEAR_SEARCH: Final[
    dict[re.Pattern[str], Callable[[re.Pattern[str], str], Iterator[re.Match[str]]]]
] = {_EMAIL: _email_matches, _JWT: _jwt_matches}


def _substitute(pattern: re.Pattern[str], replacement: str, text: str) -> str:
    """``pattern.sub(replacement, text)``, in about linear time for the patterns that need it."""
    search = _LINEAR_SEARCH.get(pattern)
    if search is None:
        return pattern.sub(replacement, text)
    pieces: list[str] = []
    end = 0
    for found in search(pattern, text):
        pieces += (text[end : found.start()], found.expand(replacement))
        end = found.end()
    return "".join((*pieces, text[end:])) if pieces else text


@dataclass(frozen=True)
class Redactor:
    """Rewrites text and attribute values. ``drop_keys`` removes attributes outright."""

    patterns: tuple[tuple[str, re.Pattern[str]], ...] = DEFAULT_PATTERNS
    replacement: str = REDACTED
    redact_cards: bool = True
    drop_keys: frozenset[str] = field(default_factory=frozenset)

    def text(self, value: str) -> str:
        out = value
        for _name, pattern in self.patterns:
            out = _substitute(pattern, self.replacement, out)
        if self.redact_cards:
            out = _CARD.sub(self._card, out)
        return out

    def _card(self, match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return self.replacement if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group(0)  # noqa: PLR2004

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.value(v) for v in value)
        return value

    def attributes(self, attributes: Mapping[str, Any] | None) -> dict[str, Any]:
        return {
            key: self.value(val)
            for key, val in (attributes or {}).items()
            if key not in self.drop_keys
        }


def redact_span(span: ReadableSpan, redactor: Redactor) -> ReadableSpan:
    """A copy of a finished span with its name, attributes, event and link attributes and status
    description redacted. Span and link contexts, timestamps and the status code are kept."""
    events = tuple(
        Event(
            name=redactor.text(e.name),
            attributes=redactor.attributes(e.attributes),
            timestamp=e.timestamp,
        )
        for e in span.events
    )
    links = tuple(Link(link.context, redactor.attributes(link.attributes)) for link in span.links)
    status = span.status
    if status.description:
        status = Status(status.status_code, redactor.text(status.description))
    return ReadableSpan(
        name=redactor.text(span.name),
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=redactor.attributes(span.attributes),
        events=events,
        links=links,
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingSpanProcessor(SpanProcessor):
    """Wrap ``delegate`` so that it only ever receives redacted spans."""

    def __init__(self, delegate: SpanProcessor, redactor: Redactor | None = None) -> None:
        self._delegate = delegate
        self._redactor = redactor or Redactor()

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        self._delegate.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        self._delegate.on_end(redact_span(span, self._redactor))

    def shutdown(self) -> None:
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._delegate.force_flush(timeout_millis)
