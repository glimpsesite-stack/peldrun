# backend/tests/test_normalizer_dialects.py
"""
Dialect-aware classify_query behaviour lock.

Complements ``test_normalizer_compat.py``, which pins the MSA
behaviour byte-for-byte. This file ADDS the dialect corpus that
was intentionally absent from the original MSA-only migration.

Contract
--------

Two invariants are locked here:

1. **Pure greetings MUST classify as ``NO_INTENT``** -- a
   greeting alone must never trigger an unintended memory
   search. Missing this for ``السلام عليكم`` (the most common
   greeting in the Arab world) was the highest-severity gap
   identified by the storage-layer audit.

2. **Mixed greeting + content MUST classify as ``LOOKUP``** --
   if a greeting is followed by a real query, the content
   portion must survive classification. A LOOSE greeting
   pattern that matches mid-string would drop the content
   silently; these tests prove our patterns are tight.

Why a separate file (not appended to test_normalizer_compat.py)
---------------------------------------------------------------

``test_normalizer_compat.py`` documents "byte-for-byte compatibility
with the pre-refactor MSA implementation". Adding dialect
snapshots there would conflate two concerns: MSA preservation
(the migration's promise) and dialect expansion (a new feature).
Keeping them apart means a future dialect addition is a visible
diff in THIS file, not a silent append to the frozen compat
corpus.

Changing a snapshot here is a deliberate dialect behaviour change
and must be accompanied by a commit message that names the
affected greeting / query.
"""
from __future__ import annotations

import pytest

from omweb.memory.storage.normalizer import QueryIntent, classify_query


# ---------------------------------------------------------------------------
# Pure greetings -> NO_INTENT
# ---------------------------------------------------------------------------


class TestIslamicGreeting:
    """The most common greeting in the Arab world -- absence was
    the highest-severity gap in the storage-layer audit."""

    @pytest.mark.parametrize(
        "query",
        [
            "\u0627\u0644\u0633\u0644\u0627\u0645 \u0639\u0644\u064a\u0643\u0645",          # al-salam alaykum
            "\u0648\u0639\u0644\u064a\u0643\u0645 \u0627\u0644\u0633\u0644\u0627\u0645",    # wa-alaykum al-salam
            "\u0633\u0644\u0627\u0645",                                                       # salam (short)
        ],
    )
    def test_islamic_greeting_is_no_intent(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.NO_INTENT, (
            f"Islamic greeting {query!r} must be NO_INTENT -- "
            f"otherwise an unintended memory search fires. "
            f"Add it to _ARABIC_SOCIAL_PATTERNS in "
            f"omweb/memory/storage/languages/arabic.py."
        )


class TestDialectGreeting:
    """Each major dialect's greeting must be NO_INTENT."""

    @pytest.mark.parametrize(
        "query",
        [
            # Egyptian
            "\u0627\u0632\u064a\u0643",                # izzayak
            "\u0627\u0632\u064a\u0643\u0645",          # izzayakum
            "\u0635\u0628\u0627\u062d \u0627\u0644\u0641\u0644",  # sabah al-fol
            "\u0645\u0633\u0627\u0621 \u0627\u0644\u0641\u0644",  # masa al-fol
            # Gulf
            "\u0634\u0644\u0648\u0646\u0643",          # shlonak
            "\u0634\u0644\u0648\u0646\u062c",          # shlonik
            "\u0647\u0644\u0627",                      # hala
            "\u064a\u0627 \u0647\u0644\u0627",         # ya hala
            # Levantine
            "\u0643\u064a\u0641\u0643",                # kifak
            "\u0643\u064a\u0641\u0643\u0645",          # kifkum
            # Maghrebi
            "\u0644\u0627\u0628\u0627\u0633",          # labas
            "\u0643\u064a\u062f\u0627\u064a\u0631",    # kidayr
        ],
    )
    def test_dialect_greeting_is_no_intent(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.NO_INTENT, (
            f"Dialect greeting {query!r} must be NO_INTENT. "
            f"Add it to _ARABIC_SOCIAL_PATTERNS in "
            f"omweb/memory/storage/languages/arabic.py."
        )


class TestGreetingResponse:
    """Response greetings including sabah/masa al-nur and
    well-wishing phrases."""

    @pytest.mark.parametrize(
        "query",
        [
            "\u0635\u0628\u0627\u062d \u0627\u0644\u0646\u0648\u0631",          # sabah al-nur
            "\u0645\u0633\u0627\u0621 \u0627\u0644\u0646\u0648\u0631",          # masa al-nur
            "\u062a\u0635\u0628\u062d \u0639\u0644\u0649 \u062e\u064a\u0631",   # tusbih ala khayr
            "\u062a\u0635\u0628\u062d\u0648\u0646 \u0639\u0644\u0649 \u062e\u064a\u0631",  # tusbihun ala khayr
            "\u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",  # ya'tik al-afya
            "\u0627\u0644\u0644\u0647 \u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",
        ],
    )
    def test_greeting_response_is_no_intent(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.NO_INTENT, (
            f"Greeting response {query!r} must be NO_INTENT. "
            f"Add it to _ARABIC_SOCIAL_PATTERNS."
        )


# ---------------------------------------------------------------------------
# Mixed greeting + content -> LOOKUP (the safety-audit class)
# ---------------------------------------------------------------------------


class TestMixedGreetingContentIsLookup:
    """A greeting followed by a real query MUST stay LOOKUP.

    This is the load-bearing safety class: a loose greeting
    pattern that matched mid-string would silently drop the
    content portion. Every case here combines a greeting (which
    matches a social pattern) with a content question; the
    classifier must return LOOKUP.
    """

    @pytest.mark.parametrize(
        "query",
        [
            "\u0627\u0644\u0633\u0644\u0627\u0645 \u0639\u0644\u064a\u0643\u0645\u060c "
            "\u0645\u0627 \u0647\u064a \u062a\u0641\u0636\u064a\u0644\u0627\u062a\u064a\u061f",

            "\u0627\u0632\u064a\u0643 \u064a\u0627 \u0645\u062d\u0645\u062f\u060c "
            "\u0639\u0627\u064a\u0632 \u0623\u0639\u0631\u0641 \u062d\u0627\u062c\u0629",

            "\u0634\u0644\u0648\u0646\u0643\u060c \u0648\u064a\u0646 \u0633\u0627\u0643\u0646\u061f",

            "\u0635\u0628\u0627\u062d \u0627\u0644\u062e\u064a\u0631\u060c "
            "\u0645\u0627 \u0647\u064a \u0642\u0647\u0648\u062a\u064a \u0627\u0644\u0645\u0641\u0636\u0644\u0629\u061f",
        ],
    )
    def test_mixed_greeting_content_is_lookup(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.LOOKUP, (
            f"Mixed greeting+content {query!r} must be LOOKUP -- "
            f"the content portion requires retrieval. If this "
            f"fails, a social pattern is matching too loosely "
            f"(probably missing an anchor or word boundary)."
        )


# ---------------------------------------------------------------------------
# MSA regression guard
# ---------------------------------------------------------------------------


class TestMsaRegression:
    """The dialect additions must NOT change MSA behaviour.

    ``test_normalizer_compat.py`` already locks this; this class
    is a fast sanity subset that makes the invariant explicit
    in the dialect file's own test suite. If a future dialect
    change loosens an MSA pattern, this fails alongside the full
    compat suite.
    """

    @pytest.mark.parametrize(
        "query",
        [
            "\u0643\u064a\u0641 \u062d\u0627\u0644\u0643",          # kayfa haluk
            "\u0635\u0628\u0627\u062d \u0627\u0644\u062e\u064a\u0631",  # sabah al-khayr
            "\u0645\u0633\u0627\u0621 \u0627\u0644\u062e\u064a\u0631",  # masa al-khayr
            "\u0645\u0646 \u0641\u0636\u0644\u0643",                # min fadlik
        ],
    )
    def test_msa_social_still_no_intent(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.NO_INTENT

    @pytest.mark.parametrize(
        "query",
        [
            "\u0645\u0627 \u0647\u064a \u0642\u0647\u0648\u062a\u064a \u0627\u0644\u0645\u0641\u0636\u0644\u0629\u061f",
            "what is my name",
            "hello world",
            "\u0645\u062d\u0645\u062f",
        ],
    )
    def test_msa_content_still_lookup(self, query: str) -> None:
        assert classify_query(query) == QueryIntent.LOOKUP


__all__ = [
    "TestIslamicGreeting",
    "TestDialectGreeting",
    "TestGreetingResponse",
    "TestMixedGreetingContentIsLookup",
    "TestMsaRegression",
]
