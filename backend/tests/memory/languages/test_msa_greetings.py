# backend/tests/memory/languages/test_msa_greetings.py
"""
MSA greeting coverage lock (added during reconciliation with
``omweb/memory/storage/languages/arabic.py``).

Every greeting here ALSO exists in omweb's ``_ARABIC_SOCIAL_PATTERNS``
so both the storage layer AND the router agree that this input
carries no retrieval intent. If the two lists drift, one layer
classifies the greeting as no_need while the other triggers a
memory search -- the exact inconsistency this file prevents.
"""
from __future__ import annotations

import pytest

from peldrun.memory.languages import GREETING_PATTERN


class TestReconciliationMsaGreetings:
    """MSA greetings added to close the omweb<->peldrun parity gap."""

    @pytest.mark.parametrize(
        "greeting",
        [
            "\u0648\u0639\u0644\u064a\u0643\u0645 \u0627\u0644\u0633\u0644\u0627\u0645",  # وعليكم السلام
            "\u0633\u0644\u0627\u0645",                                                     # سلام
            "\u0643\u064a\u0641 \u0627\u0644\u062d\u0627\u0644",                           # كيف الحال
            "\u062a\u0635\u0628\u062d \u0639\u0644\u0649 \u062e\u064a\u0631",              # تصبح على خير
            "\u062a\u0635\u0628\u062d\u0648\u0646 \u0639\u0644\u0649 \u062e\u064a\u0631",  # تصبحون على خير
            "\u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",   # يعطيك العافية
            "\u0627\u0644\u0644\u0647 \u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",  # الله يعطيك العافية
        ],
    )
    def test_msa_reconciliation_greeting(self, greeting: str) -> None:
        assert GREETING_PATTERN.match(greeting) is not None, (
            f"MSA greeting {greeting!r} did not match GREETING_PATTERN. "
            f"It must stay in sync with omweb's _ARABIC_SOCIAL_PATTERNS "
            f"-- see tests/memory/test_normalizer_dialects.py."
        )

    @pytest.mark.parametrize(
        "greeting",
        [
            # Both spelling variants of alef-maqsura final in "على/علي"
            "\u062a\u0635\u0628\u062d \u0639\u0644\u064a \u062e\u064a\u0631",  # تصبح علي خير (mobile keyboard)
            # Both taa-marbuta and folded-haa in "العافية/العافيه"
            "\u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0647",  # يعطيك العافيه
        ],
    )
    def test_spelling_variant(self, greeting: str) -> None:
        """Orthographic variants users actually type must match."""
        assert GREETING_PATTERN.match(greeting) is not None, (
            f"Spelling variant {greeting!r} did not match. "
            f"The pattern must tolerate common mobile-keyboard "
            f"substitutions (ى/ي, ة/ه)."
        )

    @pytest.mark.parametrize(
        "non_greeting",
        [
            # Ordinary MSA sentences that start with a greeting-like word.
            "\u0633\u0644\u0627\u0645\u0629 \u0631\u0623\u0633\u0647",           # سلامة رأسه (well-being)
            "\u0643\u064a\u0641 \u062d\u0627\u0644 \u0627\u0644\u0627\u0642\u062a\u0635\u0627\u062f\u061f",  # كيف حال الاقتصاد؟
        ],
    )
    def test_greeting_word_in_longer_sentence_is_not_greeting(
        self, non_greeting: str
    ) -> None:
        """A greeting word embedded in a longer content sentence
        must NOT anchor-match as a greeting.

        Note: this guards only the FULL-WORD case (سلامة != سلام).
        The mixed greeting+content case is handled at the
        ``classify_route`` layer, not here.
        """
        assert GREETING_PATTERN.match(non_greeting) is None, (
            f"{non_greeting!r} matched GREETING_PATTERN, but the "
            f"greeting-word is not at a word boundary. Pattern is "
            f"too loose."
        )


__all__ = ["TestReconciliationMsaGreetings"]
