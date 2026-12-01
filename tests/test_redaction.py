"""Redaction must stay fast on hostile text without redacting less than the patterns do."""

from __future__ import annotations

import time

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from keelgate import telemetry as tel
from keelgate.telemetry import _redaction

# ------------------------------------------------------------------ same detection as the patterns


def reference(text: str, replacement: str = _redaction.REDACTED) -> str:
    """What the patterns themselves redact: each one's own ``sub``, in order, then cards.

    This is exact but can take quadratic time, so it is only used on short strings.
    """
    redactor = tel.Redactor(patterns=(), replacement=replacement)
    for _name, pattern in _redaction.DEFAULT_PATTERNS:
        text = pattern.sub(replacement, text)
    return redactor.text(text)


FRAGMENTS = [
    "a", "Z", "1", " ", "-", ".", "@", "_", "+", "%", "/", "=", "~", "\n", "é", '"',
    "com", "c", "co", ".c", ".com", "a@b.co", "@x.org", "a" * 8, "a" * 16, "1" * 12,
    "eyJ", "-eyJ", "eyJaaaaaaaa", ".aaaaaaaa", "aaaaaaa", "sk-", "-sk-", "Bearer ", "bearer",
    "AKIA", "GB82", "4111 1111 1111 1111", "123-45-6789", "AIza", "-AIza", "hf_", "x" * 34,
]  # fmt: skip

texts = st.lists(st.sampled_from(FRAGMENTS), max_size=30).map("".join)


@settings(max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(texts)
def test_redactor_redacts_exactly_what_the_patterns_do(text: str) -> None:
    assert tel.Redactor().text(text) == reference(text)


@pytest.mark.parametrize(
    "text",
    [
        # a second address starting right where the first match ended, inside one run
        "a@b.com_x@y.org",
        "a@b.com1x@y.org+z@w.net",
        "a@b.com@c.org",
        "a@b.c@d.org",
        "a@@b.org x@y..zz",
        "bob@host.com. next@host.com, last@host",
        # a token that follows another one inside one run
        "eyJaaaaaaaa.bbbbbbbb.cccccccc-eyJdddddddd.eeeeeeee.ffffffff",
        "eyJaaaaaaaa.bbbbbbbb.cccccccc--",
        "x-eyJaaaaaaaa.bbbbbbbb.cccccccc",
        "xeyJaaaaaaaa.bbbbbbbb.cccccccc",
        "eyJ-eyJaaaaaaaa.bbbbbbbb.cccccccc",
        "eyJaaaaaaaa.short.eyJbbbbbbbb.cccccccc.dddddddd",
        "eyJaaaaaaaa.bbbbbbbb.ccccccc- tail",
    ],
)
def test_adjacent_and_overlapping_candidates_match_the_patterns(text: str) -> None:
    assert tel.Redactor().text(text) == reference(text)


@pytest.mark.parametrize("replacement", ["", "<pii>", r"<\g<0>>"])
def test_the_replacement_is_still_a_regex_template(replacement: str) -> None:
    text = "mail a@b.com token eyJaaaaaaaa.bbbbbbbb.cccccccc"
    assert tel.Redactor(replacement=replacement).text(text) == reference(text, replacement)


def test_custom_patterns_still_run() -> None:
    patterns = (*_redaction.DEFAULT_PATTERNS, ("ticket", __import__("re").compile(r"TCK-\d+")))
    assert tel.Redactor(patterns=patterns).text("a@b.com TCK-42") == "[REDACTED] [REDACTED]"


# ------------------------------------------------------------------ Google and Hugging Face keys

# Made up from repeated letters: they have the shape of a key and are not one.
GOOGLE = "AIza" + "x" * 35
HUGGING_FACE = "hf_" + "x" * 34


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param(GOOGLE, id="google"),
        pytest.param("AIza" + "aB3_-" * 7, id="google-with-dashes-and-underscores"),
        pytest.param("AIza" + "x" * 34 + "-", id="google-ending-in-a-dash"),
        pytest.param(HUGGING_FACE, id="hugging-face"),
        pytest.param("hf_" + "aB3dE6gH9k" * 3 + "Zq7w", id="hugging-face-mixed"),
    ],
)
@pytest.mark.parametrize("around", ["{}", "key={} used", '{{"token": "{}"}}', "({}).", "x\n{}\n"])
def test_google_and_hugging_face_keys_are_redacted(secret: str, around: str) -> None:
    assert tel.Redactor().text(around.format(secret)) == around.format("[REDACTED]")


@pytest.mark.parametrize(
    "text",
    [
        "Google API keys start with AIza.",
        "AIza" + "x" * 34,  # one character short
        "AIZA" + "x" * 35,  # the prefix is case-sensitive
        "xAIza" + "x" * 35,  # inside a longer word
        "hf_hub_download(repo_id, filename)",
        "set hf_cache_directory_for_downloaded_models = None",
        "hf_" + "x" * 33,  # one character short
        "HF_" + "x" * 34,
        "shf_" + "x" * 34,  # inside a longer word
        "the hf_ prefix, and huggingface.co/models",
    ],
)
def test_text_that_only_resembles_a_key_is_left_alone(text: str) -> None:
    assert tel.Redactor().text(text) == text


@pytest.mark.parametrize(
    "secret",
    [
        # Something already redacted whole must stay whole when it happens to contain a new
        # key's shape: the new patterns must not cut it up first.
        pytest.param(f"eyJ{'a' * 20}.{'b' * 20}-{GOOGLE}.{'c' * 20}", id="jwt-around-google"),
        pytest.param(f"Bearer {'a' * 20}.{HUGGING_FACE}.{'b' * 20}", id="bearer-around-hf"),
        pytest.param(f"sk-{'a' * 20}-{GOOGLE}", id="sk-key-around-google"),
        pytest.param(f"{GOOGLE}@example.com", id="email-around-google"),
    ],
)
def test_a_new_pattern_never_splits_a_secret_that_was_already_redacted(secret: str) -> None:
    assert tel.Redactor().text(f"before {secret} after") == "before [REDACTED] after"


# ------------------------------------------------------------------ very long secrets

LONG = 60_000


def body(length: int, alphabet: str = "aB3dE6gH9") -> str:
    return (alphabet * (length // len(alphabet) + 1))[:length]


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param(f"{body(LONG)}@example.com", id="email-long-local-part"),
        pytest.param(f"bob@{body(LONG)}.com", id="email-long-domain-label"),
        pytest.param(f"bob@{'mail.' * 12_000}com", id="email-many-domain-labels"),
        pytest.param(f"bob@example.{'c' * LONG}", id="email-long-top-level-domain"),
        pytest.param(f"eyJ{body(LONG)}.{body(40)}.{body(40)}", id="jwt-long-header"),
        pytest.param(f"eyJ{body(40)}.{body(LONG)}.{body(40)}", id="jwt-long-payload"),
        pytest.param(f"eyJ{body(40)}.{body(40)}.{body(LONG)}", id="jwt-long-signature"),
        pytest.param(f"eyJ{'a-eyJ' * 8_000}.{body(40)}.{body(40)}", id="jwt-many-inner-starts"),
        pytest.param(f"sk-{body(LONG)}", id="api-key"),
        pytest.param(f"sk-{'a-sk-' * 8_000}{body(20)}", id="api-key-many-inner-starts"),
        pytest.param(f"Bearer {body(LONG, 'aB3._~+/=-x')}", id="bearer-long-token"),
        pytest.param(f"Bearer{' ' * LONG}{body(40)}", id="bearer-long-gap"),
        pytest.param(f"AIza{body(LONG, 'aB3_-dE6')}", id="google-key"),
        pytest.param(f"AIza{'a-AIza' * 8_000}{body(40)}", id="google-many-inner-starts"),
        pytest.param(f"hf_{body(LONG)}", id="hugging-face-token"),
    ],
)
def test_a_very_long_secret_is_redacted_whole(secret: str) -> None:
    assert tel.Redactor().text(f"before {secret} after") == "before [REDACTED] after"


# ------------------------------------------------------------------ time grows with length

# Each builds a hostile string of about ``n`` characters. Quadratic matching takes seconds at the
# first size or tens of seconds at the second; linear matching takes well under a second at both.
HOSTILE = {
    "digits": lambda n: "1" * n,
    "letters": lambda n: "a" * n,
    "letters-and-digits": lambda n: "A1" * (n // 2),
    "dotted": lambda n: "a." * (n // 2),
    "no-top-level-domain": lambda n: "a" * (n // 2) + "@" + "a" * (n // 2),
    "dots-after-at": lambda n: "a" * (n // 2) + "@" + ".1" * (n // 4),
    "many-at-signs": lambda n: ("a" * 200 + "@") * (n // 201),
    "chained-addresses": lambda n: "a@b.cc_" * (n // 7),
    "jwt-prefixes": lambda n: ("eyJ" + "a" * 8 + "-") * (n // 12),
    "jwt-short-prefixes": lambda n: "-eyJA" * (n // 5),
    "jwt-bare-prefix": lambda n: "eyJ-" * (n // 4),
    "jwt-shared-dot": lambda n: "eyJaaaaaaaa-" * (n // 24) + "." + "a" * (n // 2),
    "jwt-two-segments": lambda n: (
        "eyJaaaaaaaa-" * (n // 36) + "." + "a" * (n // 3) + "." + "-" * (n // 3)
    ),
    "key-dashes": lambda n: "sk-" + "-" * n,
    "key-prefixes": lambda n: "sk-" * (n // 3) + "-" * 20,
    "bearer-spaces": lambda n: "bearer" + " " * n,
    "bearer-words": lambda n: "bearer " * (n // 7),
    "spaced-digits": lambda n: "1 " * (n // 2),
    "dashed-digits": lambda n: "1-" * (n // 2),
    "phone-like": lambda n: "+1 (" * (n // 4),
    "iban-like": lambda n: "AB12" * (n // 4),
    "aws-like": lambda n: "AKIA" * (n // 4),
    "google-prefixes": lambda n: "AIza-" * (n // 5),
    "google-too-short": lambda n: ("-AIza" + "a" * 30 + " ") * (n // 36),
    "hf-prefixes": lambda n: "hf_" * (n // 3),
    "hf-dashed": lambda n: "-hf_" * (n // 4),
    "hf-too-short": lambda n: ("hf_" + "a" * 33 + " ") * (n // 37),
}
SIZES = (50_000, 400_000)
LIMIT_S = 4.0  # generous: a loaded CI runner with coverage tracing must pass


@pytest.mark.parametrize("name", HOSTILE)
def test_redaction_time_grows_about_linearly(name: str) -> None:
    redactor = tel.Redactor()
    for size in SIZES:  # the smaller size first, so a regression fails quickly
        text = HOSTILE[name](size)
        started = time.perf_counter()
        redactor.text(text)
        elapsed = time.perf_counter() - started
        assert elapsed < LIMIT_S, f"{name}: {len(text)} characters took {elapsed:.1f}s"
