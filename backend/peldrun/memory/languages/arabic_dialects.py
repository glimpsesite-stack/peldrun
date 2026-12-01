# backend/peldrun/memory/languages/arabic_dialects.py
"""
PELDRUN Memory Platform - Arabic Dialect Language Pack.

Separate from ``arabic.py`` (MSA) so that dialect patterns can be
TIGHTENED without loosening the MSA pack, and so deployments can
opt in/out of dialect coverage independently of MSA.

Why separate from ``arabic.py``
-------------------------------
Dialect words collide with MSA surface forms:

    * ``أبي``   -- Gulf "I want"     vs MSA "my father" (EXCLUDED here)
    * ``بحب``   -- Egyptian "I love" vs MSA "with love"  (ANCHORED)
    * ``أبغى``  -- Gulf "I want"     vs MSA ``أبقى`` "I remain"
    * ``مشيت``  -- dialect "I went"  vs (no strong MSA collision)

Mixing them into ``arabic.py`` would force the MSA patterns to
become looser to accommodate the additional surface forms. A
separate pack keeps MSA tight and dialect patterns explicit.

Exclusion policy
----------------
Bare ``أبي`` (Gulf "I want") is DELIBERATELY EXCLUDED because
its MSA homograph "my father" is far too common. ``أبغى`` and
``ودي`` cover the same Gulf intent safely. The test suite's
``TestDialectExclusions`` enforces this exclusion.

Anchoring policy for ``بحب``
----------------------------
In MSA, ``بحب`` = "with love" (preposition ب + noun حب). In
Egyptian, ``بحب`` = "I love". The dialect pattern therefore
requires sentence-start with an optional subject pronoun
(``أنا`` / ``انا`` / ``مش``). This prevents matching MSA
constructions like ``سلمت عليه بحب`` ("I greeted him with
love"), ``كتب الرسالة بحب`` ("wrote the message with love").

Do NOT remove the ``^`` anchor without re-running
``TestDialectSafetyAudit`` -- the anchoring is what makes the
pattern safe.

Latin transliteration
---------------------
Out of scope here. The Arabic pack already carries the Latin
transliterations (``salam``, ``assalam``, ``salaam``); dialect
transliterations are not yet characterized and would be a
separate expansion.
"""

from __future__ import annotations

from peldrun.memory.domain import MemoryType
from peldrun.memory.languages.base import LanguagePack


PACK = LanguagePack(
    code="ar-dialects",
    name="Arabic Dialects",

    # ------------------------------------------------------------------
    # policies.classify_memory_type -- matched on RAW content.
    #
    # Dialect words are matched as-is (no folding) because
    # ``classify_memory_type`` runs on raw text. Hamza variants
    # that users actually type are duplicated explicitly.
    # ------------------------------------------------------------------
    type_hints={
        MemoryType.PREFERENCE: [
            # ---- Egyptian ----
            r"عايز",                   # "I want" (masc.)
            r"عاوز",                   # "I want" (variant)
            r"عايزة",                  # "I want" (fem.)
            r"عاوزة",                  # "I want" (fem. variant)
            # "بحب" (I love) MUST be sentence-start anchored: bare
            # "بحب" in MSA means "with love". See module docstring.
            r"^(?:أنا\s+|انا\s+|مش\s+)?بحب\b",
            # ---- Gulf ----
            r"أبغى",                   # "I want" (ghayn, not qaf)
            r"ابغى",                   # "I want" (no hamza)
            r"ودي\s+",                 # "I'd like" (ودي + verb)
            # ---- Levantine ----
            r"بدي",                    # "I want"
            r"بدى",                    # "I want" (variant)
            # ---- Maghrebi ----
            r"بغيت",                   # "I want"
            r"كنحب",                   # "I love"
        ],
        MemoryType.EPISODIC: [
            # Dialect "I went" (Egyptian / Maghrebi). MSA already
            # has "رحت" (added in Phase A) and "ذهبت" / "سافرت";
            # "مشيت" is the dialect counterpart.
            r"مشيت",                   # "I went" (dialect)
        ],
    },

    # ------------------------------------------------------------------
    # router.classify_route -- matched against RAW content.
    #
    # The aggregator wraps this list with ``^(?:...)\b``, so no
    # ``^`` or ``\b`` in the patterns themselves. Greetings must
    # start the string (or be preceded only by non-word chars).
    # ------------------------------------------------------------------
    greeting_patterns=[
        # ---- Egyptian ----
        r"ازيك",
        r"إزيك",
        r"ازيكم",                  # "izzayakum" (plural)
        r"صباح\s+الفل",            # "sabah al-fol" (Egyptian "flower morning")
        r"مساء\s+الفل",            # "masa al-fol" (Egyptian evening variant)
        # ---- Gulf ----
        r"شلونك",
        r"شلونج",
        r"شخبارك",
        r"هلا",                    # "hala" (short Gulf greeting)
        r"يا\s+هلا",               # "ya hala" (Gulf, emphatic)
        # ---- Levantine ----
        r"كيفك",
        r"كيف\s+حالك",
        r"كيفكم",                  # "kifkum" (plural)
        # ---- Maghrebi ----
        r"لاباس",
        r"كيداير",
    ],

    # ------------------------------------------------------------------
    # router.classify_route -- searched ANYWHERE in the query.
    #
    # Every pattern is a MULTI-WORD specific phrase. No bare "أ"
    # prefix, no generic single-verb fragments -- those would
    # match ordinary MSA declaratives (أعمل / أفكر / أشكر) and
    # destroy DIRECTED precision. See
    # ``TestDialectSafetyAudit::test_msa_declarative_does_not_trigger_directed``.
    # ------------------------------------------------------------------
    directed_patterns=[
        # ---- Egyptian ----
        r"عارف\s+عني",              # "you know about me"
        r"تعرف\s+عني",              # "you know about me"
        r"فاكرني",                  # "do you remember me"
        r"بتفتكرني",                # "do you remember me"
        r"افتكرني",                 # "remember me"
        # ---- Gulf ----
        r"تدري\s+عني",              # "you know about me"
        # ---- Levantine ----
        r"بتعرف\s+عني",             # "you know about me"
        # ---- Maghrebi ----
        r"تعرف\s+عليا",             # "you know about me"
        r"عارف\s+عليا",             # "you know about me"
        r"عرفت\s+عليا",             # "you knew about me"
    ],
)


__all__ = ["PACK"]
