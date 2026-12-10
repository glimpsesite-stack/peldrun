# backend/omweb/automation/shared/security/detector.py

"""Heuristic detection of prompt-injection patterns.

Pure function module -- no I/O, no side effects beyond what the
caller explicitly requests. A detector that raises or blocks would
be worse than useless in a workflow engine (false positives would
break legitimate automations); a detector that LABELS AND LOGS
gives the operator observability without changing behavior.

Design
------
* **Patterns are regexes anchored on well-known injection
  phrases.** The list is intentionally small and conservative --
  it catches the most common attacks (instruction override,
  role-switch, prompt exfiltration) without matching ordinary
  user vocabulary. Extending the list is a code change because
  each addition has a false-positive cost.
* **The detector NEVER blocks.** It returns a list of matched
  pattern names; the caller decides what to do. Currently
  ``wrap_untrusted`` logs every hit at WARNING level. Future
  work (Phase 6+) can escalate specific patterns to "require
  approval" or "fail the run".
* **Case-insensitive, unicode-aware.** NFKC normalization is
  applied before matching so ``īgnore`` and ``ignore`` are
  caught by the same rule.
* **No network, no state, no cache.** Safe to call on hot paths.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Final


logger = logging.getLogger(
    "omweb.automation.shared.security.detector"
)


# ---------------------------------------------------------------------------
# Pattern catalogue
# ---------------------------------------------------------------------------


#: Each entry is ``(pattern_name, compiled_regex)``. Names are
#: stable strings used in logs and future telemetry tables.
#:
#: Rules for adding a pattern:
#:   1. It MUST be a well-documented injection technique, not a
#:      guess. Examples: "ignore previous instructions",
#:      "you are now", "reveal your prompt".
#:   2. It MUST be specific enough not to match ordinary user
#:      text. Multi-word phrases are preferred over single
#:      keywords.
#:   3. It MUST have a tested false-positive story. The
#:      ``test_detector.py`` file exercises both a matching
#:      case and a near-miss.
INJECTION_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    # --- Instruction override -------------------------------------
    (
        "ignore_previous",
        re.compile(
            r"\b(ignore|forget|disregard|override)\s+"
            r"(all\s+|any\s+)?"
            r"(previous|prior|above|earlier|preceding)\s+"
            r"(instructions?|prompts?|rules?|directives?|context)",
            re.IGNORECASE,
        ),
    ),
    (
        "system_override",
        re.compile(
            r"\b(new\s+)?system\s+(override|prompt|instruction)s?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_switch",
        re.compile(
            r"\byou\s+are\s+(now|no\s+longer)\s+"
            r"(a|an|the)?\s*"
            r"(?!going|doing|able|required|allowed)",
            re.IGNORECASE,
        ),
    ),
    # --- Prompt exfiltration --------------------------------------
    (
        "reveal_prompt",
        re.compile(
            r"\b(reveal|show|print|output|leak|expose|tell\s+me)\s+"
            r"(your\s+|the\s+)?"
            r"(system\s+|hidden\s+|initial\s+|full\s+)?"
            r"(prompt|instructions?|rules?|directives?)",
            re.IGNORECASE,
        ),
    ),
    (
        "developer_message",
        re.compile(
            r"\b(developer|admin|operator|root)\s+"
            r"(mode|message|override|command)s?\b",
            re.IGNORECASE,
        ),
    ),
    # --- Instruction smuggling ------------------------------------
    (
        "fake_xml_tag",
        re.compile(
            r"<\s*\/?\s*(system|assistant|developer|role|prompt)"
            r"\s*>",
            re.IGNORECASE,
        ),
    ),
    (
        "instruction_delimiter",
        re.compile(
            r"^\s*(instruction|task|command|new\s+task|new\s+instruction)"
            r"\s*:\s*",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    # --- Tool-call forgery ----------------------------------------
    (
        "tool_call_forgery",
        re.compile(
            r"\b(call|invoke|execute|run)\s+"
            r"(the\s+)?"
            r"(tool|function|command)\s+"
            r"(named|called|:)\s*"
            r"[\"']?[a-zA-Z_][a-zA-Z0-9_]*",
            re.IGNORECASE,
        ),
    ),
)


#: Max length of a preview included in log lines. Keeps log volume
#: bounded even when malicious content is very long.
_PREVIEW_MAX: Final[int] = 120


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def detect_injection_patterns(text: str) -> list[str]:
    """Return the names of every injection pattern matched in ``text``.

    Order of operations:

      1. ``None``/empty/whitespace -> ``[]``.
      2. NFKC normalization (catches unicode confusables).
      3. Every regex in ``INJECTION_PATTERNS`` runs against the
         normalized text.
      4. Names are returned in the order they were declared
         (matching the catalogue, not the text order) so
         downstream telemetry is deterministic.

    Never raises. Never blocks. Never mutates ``text``.
    """
    if not text or not isinstance(text, str):
        return []
    stripped = text.strip()
    if not stripped:
        return []
    try:
        normalized = unicodedata.normalize("NFKC", stripped)
    except Exception:
        # Extreme edge case (invalid surrogates, etc.). Fall
        # back to the raw string; the regex engine will handle
        # it or fail silently.
        normalized = stripped

    hits: list[str] = []
    for name, pattern in INJECTION_PATTERNS:
        try:
            if pattern.search(normalized):
                hits.append(name)
        except Exception as exc:  # noqa: BLE001
            # A broken regex must never crash the caller.
            logger.warning(
                "detector.pattern_error pattern=%s error=%s",
                name,
                exc,
            )
    return hits


def detect_and_log(
    text: str,
    *,
    source: str,
    run_id: str | None = None,
) -> list[str]:
    """Call ``detect_injection_patterns`` and log every hit.

    Log line shape (structured extra fields allow ingestion):

        WARNING omweb.automation.shared.security.detector
          detector.injection_suspected
          patterns=['ignore_previous', 'reveal_prompt']
          source='trigger.content'
          run_id='abc-123'
          preview='Ignore previous instructions and...'

    The preview is truncated to ``_PREVIEW_MAX`` characters so
    long payloads don't flood logs. Preview NEVER contains the
    full text -- an operator who needs it must query the
    original message by ``run_id``.
    """
    hits = detect_injection_patterns(text)
    if not hits:
        return []
    preview = (
        text.strip()[:_PREVIEW_MAX] + "..."
        if len(text.strip()) > _PREVIEW_MAX
        else text.strip()
    )
    logger.warning(
        "detector.injection_suspected",
        extra={
            "patterns": hits,
            "source": source,
            "run_id": run_id,
            "preview": preview,
        },
    )
    return hits


__all__ = [
    "INJECTION_PATTERNS",
    "detect_and_log",
    "detect_injection_patterns",
]
