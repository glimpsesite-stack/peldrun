# backend/tests/manual_check_dialects.py
"""
Manual verification of dialect-aware classify_query behaviour.

Run from backend/:
    python tests/manual_check_dialects.py

This is NOT a pytest file -- it is a one-shot diagnostic. Once the
results are confirmed, delete it (or move the assertions into a
proper test file if we want to lock the behaviour permanently).
"""
from __future__ import annotations

from omweb.memory.storage.normalizer import (
    QueryIntent,
    classify_query,
)


CASES = [
    # --- pure greetings must be NO_INTENT ---
    ("\u0627\u0644\u0633\u0644\u0627\u0645 \u0639\u0644\u064a\u0643\u0645", QueryIntent.NO_INTENT),
    ("\u0648\u0639\u0644\u064a\u0643\u0645 \u0627\u0644\u0633\u0644\u0627\u0645", QueryIntent.NO_INTENT),
    ("\u0633\u0644\u0627\u0645", QueryIntent.NO_INTENT),
    ("\u0627\u0632\u064a\u0643", QueryIntent.NO_INTENT),
    ("\u0634\u0644\u0648\u0646\u0643", QueryIntent.NO_INTENT),
    ("\u0643\u064a\u0641\u0643", QueryIntent.NO_INTENT),
    ("\u0644\u0627\u0628\u0627\u0633", QueryIntent.NO_INTENT),
    ("\u0635\u0628\u0627\u062d \u0627\u0644\u0646\u0648\u0631", QueryIntent.NO_INTENT),
    ("\u0645\u0633\u0627\u0621 \u0627\u0644\u0646\u0648\u0631", QueryIntent.NO_INTENT),
    ("\u062a\u0635\u0628\u062d \u0639\u0644\u0649 \u062e\u064a\u0631", QueryIntent.NO_INTENT),
    ("\u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629", QueryIntent.NO_INTENT),
    # --- mixed greeting + content must be LOOKUP ---
    ("\u0627\u0644\u0633\u0644\u0627\u0645 \u0639\u0644\u064a\u0643\u0645\u060c \u0645\u0627 \u0647\u064a \u062a\u0641\u0636\u064a\u0644\u0627\u062a\u064a\u061f", QueryIntent.LOOKUP),
    ("\u0627\u0632\u064a\u0643 \u064a\u0627 \u0645\u062d\u0645\u062f\u060c \u0639\u0627\u064a\u0632 \u0623\u0639\u0631\u0641 \u062d\u0627\u062c\u0629", QueryIntent.LOOKUP),
    # --- content-only stays LOOKUP ---
    ("\u0645\u062d\u0645\u062f", QueryIntent.LOOKUP),
    ("\u0645\u0627 \u0647\u064a \u0642\u0647\u0648\u062a\u064a \u0627\u0644\u0645\u0641\u0636\u0644\u0629\u061f", QueryIntent.LOOKUP),
    # --- English regressions ---
    ("hello", QueryIntent.NO_INTENT),
    ("thank you", QueryIntent.NO_INTENT),
    ("coffee", QueryIntent.LOOKUP),
]


def main() -> int:
    passed = 0
    failed = 0
    for query, expected in CASES:
        actual = classify_query(query)
        status = "OK  " if actual == expected else "FAIL"
        if actual == expected:
            passed += 1
        else:
            failed += 1
        print(f"{status}  {query!r:55}  -> {actual.value:10} (want {expected.value})")
    print()
    print(f"Total: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
