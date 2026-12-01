# backend/manual_check_greetings.py
"""
Manual verification of the greetings added in the reconciliation
pass (arabic.py MSA + arabic_dialects.py).

Run from backend/:
    python manual_check_greetings.py
"""
from __future__ import annotations

from peldrun.memory.languages import GREETING_PATTERN


CASES = [
    # --- New in arabic.py (MSA) ---
    "\u0648\u0639\u0644\u064a\u0643\u0645 \u0627\u0644\u0633\u0644\u0627\u0645",       # وعليكم السلام
    "\u0633\u0644\u0627\u0645",                                                          # سلام
    "\u0643\u064a\u0641 \u0627\u0644\u062d\u0627\u0644",                                # كيف الحال
    "\u062a\u0635\u0628\u062d \u0639\u0644\u0649 \u062e\u064a\u0631",                   # تصبح على خير
    "\u062a\u0635\u0628\u062d\u0648\u0646 \u0639\u0644\u0649 \u062e\u064a\u0631",       # تصبحون على خير
    "\u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",        # يعطيك العافية
    "\u0627\u0644\u0644\u0647 \u064a\u0639\u0637\u064a\u0643 \u0627\u0644\u0639\u0627\u0641\u064a\u0629",  # الله يعطيك العافية
    # --- New in arabic_dialects.py ---
    "\u0627\u0632\u064a\u0643\u0645",                                                    # ازيكم
    "\u0635\u0628\u0627\u062d \u0627\u0644\u0641\u0644",                                # صباح الفل
    "\u0645\u0633\u0627\u0621 \u0627\u0644\u0641\u0644",                                # مساء الفل
    "\u0647\u0644\u0627",                                                                # هلا
    "\u064a\u0627 \u0647\u0644\u0627",                                                   # يا هلا
    "\u0643\u064a\u0641\u0643\u0645",                                                    # كيفكم
    # --- Pre-existing (regression sanity) ---
    "\u0645\u0631\u062d\u0628\u0627",                                                    # مرحبا
    "\u0627\u0644\u0633\u0644\u0627\u0645 \u0639\u0644\u064a\u0643\u0645",              # السلام عليكم
    "\u0627\u0632\u064a\u0643",                                                          # ازيك
]


def main() -> int:
    failed = 0
    for q in CASES:
        ok = GREETING_PATTERN.match(q) is not None
        if not ok:
            failed += 1
        print(f"{'OK  ' if ok else 'FAIL'}  {q!r}")
    print()
    print(f"Total: {len(CASES) - failed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
