# tests/memory/languages/test_arabic_dialects.py
"""
PELDRUN Memory Platform - Arabic Dialect Pack Tests (TDD Contract).

RED-PHASE CONTRACT
------------------
This file is the executable specification for
``peldrun/memory/languages/arabic_dialects.py``. It is written
BEFORE the implementation, following test-driven development:

    1. Write the tests (this file).            <- you are here
    2. Run them -> dialect tests FAIL,
                    safety tests PASS.
    3. Write ``arabic_dialects.py``.
    4. Run again -> ALL PASS.
    5. Register the pack in ``LANGUAGES`` (see ``__init__.py``).
    6. Run the full memory test suite -> no MSA regressions.

The tests target the PUBLIC aggregator API
(``peldrun.memory.languages``) and ``policies.classify_memory_type``.
They never import the dialect module directly, so they remain
valid regardless of internal implementation details.

WHY A SEPARATE PACK (not patches inside ``arabic.py``)
------------------------------------------------------
Dialect words frequently collide with MSA words:

    * ``أبي``   = "I want" (Gulf)      vs "my father" (MSA)
    * ``بحب``   = "I love" (Egyptian)  vs "with love" (MSA)
    * ``أبغى``  = "I want" (Gulf)      vs near-collision with
                                          MSA ``أبقى`` "I remain"
    * ``بدي``   = "I want" (Levantine) vs (unused in MSA)
    * ``بغيت``  = "I want" (Maghrebi)  vs (unused in MSA)
    * ``رحت``   = "I went" (dialect)   vs (same in MSA, safe)

Blindly adding these to ``arabic.py``'s ``type_hints`` would
misclassify MSA sentences containing the homograph. A separate
pack lets the dialect patterns be TIGHTER (sentence-start
anchored, or requiring a following noun/verb) without loosening
the MSA pack's existing tightness.

It also keeps dialect coverage operator-controlled: some
deployments may prefer MSA-only extraction. A separate pack
that can be registered or omitted at deployment preserves
that choice.

THE SAFETY AUDIT -- the load-bearing class
------------------------------------------
``TestDialectSafetyAudit`` asserts that MSA neutral text
containing a dialect homograph is NOT misclassified. These
tests MUST pass BEFORE the dialect pack is written (proving
MSA is safe today) AND MUST STILL PASS after (proving the
dialect pack did not introduce regressions).

A failure here means: a dialect pattern is too loose and is
matching MSA content. The fix is to tighten the pattern
(anchor at sentence start, require a following verb, use the
correct letter), NOT to relax the test.

EXCLUDED PATTERNS -- documented, not forgotten
----------------------------------------------
Some dialect words are DELIBERATELY excluded. The reasons are
recorded in the test method names and docstrings so a future
contributor cannot re-add them "helpfully":

    * Bare ``أبي`` (Gulf "I want") -- excluded. Its MSA
      homograph "my father" is far too common. ``أبغى`` and
      ``ودي`` cover the same intent safely.
    * Bare ``بحب`` (Egyptian "I love") -- included ONLY with
      a sentence-start anchor or ``أنا`` prefix, because MSA
      "بحب" = "with love". See the anchored pattern test.

These exclusions are enforced by tests, not by convention.
"""
from __future__ import annotations

import pytest

from peldrun.memory.domain import MemoryType
from peldrun.memory.languages import (
    DIRECTED_PATTERN,
    GREETING_PATTERN,
    LANGUAGE_BY_CODE,
    LANGUAGES,
)
from peldrun.memory.services.policies import classify_memory_type


#: BCP-47 code the dialect pack MUST register under. Distinct
#: from "ar" (MSA) so the two packs are independently
#: registerable / omittable.
DIALECT_CODE = "ar-dialects"


# ---------------------------------------------------------------------------
# Pack registration
# ---------------------------------------------------------------------------


class TestDialectPackRegistration:
    """The dialect pack must exist and be wired into the aggregator."""

    def test_pack_is_registered_by_code(self) -> None:
        """``LANGUAGE_BY_CODE`` must contain the dialect pack."""
        assert DIALECT_CODE in LANGUAGE_BY_CODE, (
            f"Dialect pack {DIALECT_CODE!r} is not registered. "
            f"Add it to ``LANGUAGES`` in "
            f"``peldrun/memory/languages/__init__.py``."
        )

    def test_pack_is_in_languages_tuple(self) -> None:
        """``LANGUAGES`` must contain the dialect pack's code."""
        codes = [pack.code for pack in LANGUAGES]
        assert DIALECT_CODE in codes, (
            f"{DIALECT_CODE!r} missing from LANGUAGES tuple. "
            f"Current codes: {codes}"
        )

    def test_pack_name_is_non_empty(self) -> None:
        """The pack must declare a human-readable name."""
        pack = LANGUAGE_BY_CODE[DIALECT_CODE]
        assert pack.name and isinstance(pack.name, str)


# ---------------------------------------------------------------------------
# DIRECTED patterns -- recall phrasings across dialects
# ---------------------------------------------------------------------------


class TestDialectDirectedPatterns:
    """Every major dialect's "what do you know about me?" phrasings
    must trigger the DIRECTED recall route."""

    @pytest.mark.parametrize(
        "query",
        [
            # ---- Egyptian ----
            "انت عارف عني ايه",
            "انت عارف عني ايش",
            "تعرف عني حاجة",
            "انت فاكرني",
            "فاكرني",
            "بتفتكرني",
            "افتكرني",
            # ---- Gulf ----
            "وش تعرف عني",
            "وش تدري عني",
            "تدري عني شي",
            "انت تذكرني",
            "تذكرني",
            "وش عارف عني",
            # ---- Levantine ----
            "شو بتعرف عني",
            "بتعرف عني شي",
            "بتتذكرني",
            "شو بتتذكر عني",
            # ---- Maghrebi ----
            "شنو تعرف عليا",
            "واش عارف عليا",
            "واش متذكرني",
            "شنو عرفت عليا",
        ],
    )
    def test_directed_recall(self, query: str) -> None:
        """Recall phrasing in any dialect must set DIRECTED."""
        assert DIRECTED_PATTERN.search(query) is not None, (
            f"Dialect recall phrasing {query!r} did not match "
            f"DIRECTED_PATTERN. Add it to the dialect pack's "
            f"``directed_patterns`` list."
        )


# ---------------------------------------------------------------------------
# TYPE_HINTS -- PREFERENCE across dialects
# ---------------------------------------------------------------------------


class TestDialectTypeHintsPreference:
    """Preference statements phrased in dialect must classify as
    ``MemoryType.PREFERENCE``."""

    @pytest.mark.parametrize(
        "text",
        [
            # ---- Egyptian ----
            "عايز قهوة سادة",
            "عاوز قهوة سادة",
            "أنا بحب القهوة السوداء",
            "انا بحب القهوة السوداء",
            "مش بحب القهوة السادة",
            # ---- Gulf ----
            "أبغى قهوة سادة",
            "ابغى قهوة سادة",
            "ودي أروح البحر",
            # ---- Levantine ----
            "بدي قهوة سادة",
            "أنا بحب القهوة",
            # ---- Maghrebi ----
            "بغيت قهوة سادة",
            "كنحب القهوة",
        ],
    )
    def test_preference(self, text: str) -> None:
        """Dialect preference statement -> PREFERENCE type."""
        assert classify_memory_type(text) == MemoryType.PREFERENCE, (
            f"Dialect preference {text!r} did not classify as "
            f"PREFERENCE. Add it to the dialect pack's "
            f"``type_hints[MemoryType.PREFERENCE]`` list."
        )


# ---------------------------------------------------------------------------
# TYPE_HINTS -- EPISODIC across dialects
# ---------------------------------------------------------------------------


class TestDialectTypeHintsEpisodic:
    """Past-event statements phrased in dialect must classify as
    ``MemoryType.EPISODIC``."""

    @pytest.mark.parametrize(
        "text",
        [
            "رحت مصر",
            "رحت الغردقة الصيف اللي فات",
            "مشيت لمصر",
            "مشيت الغردقة",
        ],
    )
    def test_episodic(self, text: str) -> None:
        """Dialect past-event statement -> EPISODIC type."""
        assert classify_memory_type(text) == MemoryType.EPISODIC, (
            f"Dialect past event {text!r} did not classify as "
            f"EPISODIC. Add it to the dialect pack's "
            f"``type_hints[MemoryType.EPISODIC]`` list."
        )


# ---------------------------------------------------------------------------
# GREETING patterns -- dialect greetings
# ---------------------------------------------------------------------------


class TestDialectGreetingPatterns:
    """Dialect greetings must trigger the GREETING route (anchored
    at sentence start)."""

    @pytest.mark.parametrize(
        "greeting",
        [
            # ---- Egyptian ----
            "ازيك",
            "إزيك",
            "ازيك يا صاحبي",
            # ---- Gulf ----
            "شلونك",
            "شلونج",
            "شخبارك",
            # ---- Levantine ----
            "كيفك",
            "كيف حالك",
            # ---- Maghrebi ----
            "لاباس",
            "كيداير",
        ],
    )
    def test_dialect_greeting(self, greeting: str) -> None:
        """Dialect greeting -> GREETING_PATTERN.match succeeds."""
        assert GREETING_PATTERN.match(greeting) is not None, (
            f"Dialect greeting {greeting!r} did not match "
            f"GREETING_PATTERN. Add it to the dialect pack's "
            f"``greeting_patterns`` list."
        )

    @pytest.mark.parametrize(
        "greeting",
        [
            "\u0627\u0632\u064a\u0643\u0645",                   # ازيكم (Egyptian plural)
            "\u0635\u0628\u0627\u062d \u0627\u0644\u0641\u0644", # صباح الفل (Egyptian)
            "\u0645\u0633\u0627\u0621 \u0627\u0644\u0641\u0644", # مساء الفل (Egyptian)
            "\u0647\u0644\u0627",                                # هلا (Gulf short)
            "\u064a\u0627 \u0647\u0644\u0627",                   # يا هلا (Gulf emphatic)
            "\u0643\u064a\u0641\u0643\u0645",                    # كيفكم (Levantine plural)
        ],
    )
    def test_reconciliation_greetings(self, greeting: str) -> None:
        """Greetings added during the omweb<->peldrun reconciliation.

        These mirror entries already present in
        ``omweb/memory/storage/languages/arabic.py``'s
        ``_ARABIC_SOCIAL_PATTERNS`` so both layers agree on what
        counts as a greeting. Removing any of these without a
        corresponding omweb change breaks parity.
        """
        assert GREETING_PATTERN.match(greeting) is not None, (
            f"Reconciliation greeting {greeting!r} did not match "
            f"GREETING_PATTERN. It must stay in sync with the omweb "
            f"social_patterns -- see test_normalizer_dialects.py."
        )


# ---------------------------------------------------------------------------
# SAFETY AUDIT -- the load-bearing class
# ---------------------------------------------------------------------------


class TestDialectSafetyAudit:
    """Every dialect homograph must be pattern-tight enough that MSA
    sentences containing the same surface word are NOT misclassified.

    A failure here means a dialect pattern leaked into MSA
    classification. Fix the pattern; do not relax the test.
    """

    # ------------------------------------------------------------------
    # 'أبي' -- Gulf "I want" vs MSA "my father"
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "msa_text",
        [
            "أبي يعمل طبيباً في المنصورة",
            "أبي رجل طيب",
            "أبي قال لي أمس",
            "زرت أبي أمس",
            "قابلت أبي في السوق",
            "أبي وأمي في القاهرة",
        ],
    )
    def test_msa_my_father_is_not_preference(self, msa_text: str) -> None:
        """MSA 'أبي' (my father) must not be classified as PREFERENCE.

        The Gulf dialect word ``أبي`` (I want) is DELIBERATELY
        EXCLUDED from the dialect pack because its MSA homograph
        is far too common. ``أبغى`` and ``ودي`` cover the same
        intent without the collision. This test enforces that
        exclusion.
        """
        result = classify_memory_type(msa_text)
        assert result != MemoryType.PREFERENCE, (
            f"MSA text {msa_text!r} was misclassified as "
            f"PREFERENCE. A dialect pattern for Gulf 'I want' is "
            f"matching MSA 'أبي' (my father). Bare 'أبي' MUST NOT "
            f"be included in the dialect pack's PREFERENCE hints. "
            f"Use 'أبغى' or 'ودي' instead."
        )

    # ------------------------------------------------------------------
    # 'بحب' -- Egyptian "I love" vs MSA "with love"
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "msa_text",
        [
            "سلمت عليه بحب",
            "تحدثت معه بحب",
            "استقبلته بحب",
            "كتب الرسالة بحب",
        ],
    )
    def test_msa_with_love_is_not_preference(self, msa_text: str) -> None:
        """MSA 'بحب' (with love) must not be classified as PREFERENCE.

        In Egyptian Arabic, ``بحب`` = "I love". In MSA, ``بحب`` =
        "with love" (ب + حب). The dialect pack MUST anchor the
        Egyptian pattern to sentence-start (or require an
        explicit ``أنا`` prefix) so the MSA construction
        ("verb + بحب + object") does not false-positive.
        """
        result = classify_memory_type(msa_text)
        assert result != MemoryType.PREFERENCE, (
            f"MSA text {msa_text!r} was misclassified as "
            f"PREFERENCE. 'بحب' in MSA means 'with love'. The "
            f"Egyptian pattern MUST be anchored (sentence-start "
            f"or 'أنا' prefix) so it does not match the MSA "
            f"construction."
        )

    # ------------------------------------------------------------------
    # 'أبغى' vs 'أبقى' -- single-letter collision
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "msa_text",
        [
            "أبقى هنا حتى الصباح",
            "أبقى في البيت اليوم",
            "أبقى معك دائماً",
        ],
    )
    def test_msa_remain_is_not_preference(self, msa_text: str) -> None:
        """MSA 'أبقى' (I remain) must not match Gulf 'أبغى' (I want).

        The two words differ only in the second letter (غ vs ق).
        A dialect pattern using the wrong letter, or a character
        class, would cause this false positive.
        """
        result = classify_memory_type(msa_text)
        assert result != MemoryType.PREFERENCE, (
            f"MSA text {msa_text!r} was misclassified as "
            f"PREFERENCE. 'أبقى' (I remain) matched the Gulf "
            f"'أبغى' (I want) pattern. Verify the pattern uses "
            f"the letter غ (ghayn), not ق (qaf)."
        )

    # ------------------------------------------------------------------
    # Directives must not over-trigger on MSA content
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "msa_text",
        [
            "أعمل في شركة كبيرة",
            "أفكر في السفر إلى مصر",
            "أشكرك على المساعدة",
        ],
    )
    def test_msa_declarative_does_not_trigger_directed(
        self, msa_text: str
    ) -> None:
        """MSA declarative statements must not trigger DIRECTED.

        This guards against over-broad dialect patterns like a
        bare ``أ`` prefix or an overly generic verb fragment
        accidentally matching ordinary declarative MSA.
        """
        assert DIRECTED_PATTERN.search(msa_text) is None, (
            f"MSA declarative {msa_text!r} unexpectedly matched "
            f"DIRECTED_PATTERN. A dialect pattern is too broad. "
            f"Tighten it (add word boundaries, require the full "
            f"dialect word, or anchor at sentence start)."
        )


# ---------------------------------------------------------------------------
# Documented exclusions -- the tests make them impossible to forget
# ---------------------------------------------------------------------------


class TestDialectExclusions:
    """Patterns deliberately excluded from the dialect pack.

    These tests document WHY an exclusion exists, so a future
    contributor cannot re-add the pattern "helpfully" without
    the safety audit catching the regression.
    """

    def test_bare_abi_not_in_preference_hints(self) -> None:
        """Gulf 'أبي' (I want) is EXCLUDED from PREFERENCE hints.

        Reason: its MSA homograph "my father" is far too common.
        ``أبغى`` and ``ودي`` cover the same intent safely. If
        this test fails, someone added bare 'أبي' to the pack --
        which would break ``TestDialectSafetyAudit``.
        """
        result = classify_memory_type("أبي رجل طيب")
        assert result != MemoryType.PREFERENCE

    def test_generic_verb_prefix_not_used(self) -> None:
        """Bare 'أ' as a dialect prefix is EXCLUDED.

        ``أ`` is a common first letter of MSA verbs (أعمل، أفكر،
        أشكر). A dialect pattern using a bare ``أ`` prefix would
        match nearly all MSA first-person verbs and destroy
        classification accuracy. Full dialect words only.
        """
        # Sanity: a canonical MSA first-person verb with no
        # dialect marker must not be classified.
        result = classify_memory_type("أعمل في شركة كبيرة")
        assert result is None or result not in (
            MemoryType.PREFERENCE,
            MemoryType.EPISODIC,
            MemoryType.PROCEDURAL,
            MemoryType.DECISION,
        )


__all__ = [
    "DIALECT_CODE",
]
