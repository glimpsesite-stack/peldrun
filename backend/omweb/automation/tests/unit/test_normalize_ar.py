# backend/omweb/automation/tests/unit/test_normalize_ar.py

"""Unit tests for Arabic normalization."""

from __future__ import annotations

import pytest

from omweb.automation.knowledge.normalize_ar import (
    normalize_arabic,
)


class TestNormalizeArabic:
    def test_variants_collapse(self) -> None:
        """Alef/yaa/taa variants collapse to their base form."""
        assert normalize_arabic("أحمد") == "احمد"
        assert normalize_arabic("إبراهيم") == "ابراهيم"
        assert normalize_arabic("آمن") == "امن"
        assert normalize_arabic("مدرسة") == "مدرسه"
        assert normalize_arabic("على") == "علي"

    def test_idempotent(self) -> None:
        """Applying normalization twice equals applying it once."""
        samples = [
            "أحمد إبراهيم",
            "كتابٌ جديد",
            "الـــلـــه",
            "",
            "Hello, World!",
            "عربى + English + 123",
        ]
        for sample in samples:
            once = normalize_arabic(sample)
            twice = normalize_arabic(once)
            assert once == twice, f"Non-idempotent for {sample!r}"
