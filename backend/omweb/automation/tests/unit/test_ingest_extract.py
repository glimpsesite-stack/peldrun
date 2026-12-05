# backend/omweb/automation/tests/unit/test_ingest_extract.py

"""Unit tests for the knowledge ingest layer.

Covers:

  * ``detect.py``  -- magic-byte and extension detection.
  * ``extract.py`` -- text/html/unknown extraction, degraded
                       signaling, encoding safety.
  * ``archive.py`` -- ZIP/TAR extraction, traversal rejection,
                       cap enforcement.
  * ``pdf.py``     -- best-effort inspection, missing-pypdf
                       fallback.

The tests avoid optional dependencies where possible:
PDF/DOCX/XLSX extraction requires them, so those tests assert
on the graceful-degradation path when the dep is missing, and
skip the positive path when it is installed. This keeps CI
green on minimal installs.
"""

from __future__ import annotations

import io
import tarfile
import zipfile

import pytest

from omweb.automation.knowledge.ingest.archive import (
    ArchiveKind,
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_MEMBER_BYTES,
    extract_archive,
)
from omweb.automation.knowledge.ingest.detect import (
    ExtractorKind,
    detect_kind,
)
from omweb.automation.knowledge.ingest.extract import (
    ExtractResult,
    extract_text,
)
from omweb.automation.knowledge.ingest.pdf import (
    DEFAULT_MAX_PAGES,
    inspect_pdf,
    is_pdf_too_large,
)


# ===========================================================================
# detect_kind
# ===========================================================================


class TestDetectKind:
    def test_pdf_by_magic(self) -> None:
        assert (
            detect_kind(filename="x", head_bytes=b"%PDF-1.7\n")
            is ExtractorKind.PDF
        )

    def test_zip_by_magic(self) -> None:
        assert (
            detect_kind(filename="x", head_bytes=b"PK\x03\x04")
            is ExtractorKind.ZIP
        )

    def test_docx_uses_zip_magic_plus_extension(self) -> None:
        assert (
            detect_kind(
                filename="report.docx",
                head_bytes=b"PK\x03\x04",
            )
            is ExtractorKind.DOCX
        )

    def test_xlsx_uses_zip_magic_plus_extension(self) -> None:
        assert (
            detect_kind(
                filename="data.xlsx",
                head_bytes=b"PK\x03\x04",
            )
            is ExtractorKind.XLSX
        )

    def test_gzip_tar_by_magic(self) -> None:
        assert (
            detect_kind(filename="x.tgz", head_bytes=b"\x1f\x8b")
            is ExtractorKind.TAR
        )

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("readme.md", ExtractorKind.TEXT),
            ("notes.txt", ExtractorKind.TEXT),
            ("page.html", ExtractorKind.HTML),
            ("page.htm", ExtractorKind.HTML),
            ("doc.pdf", ExtractorKind.PDF),
            ("data.zip", ExtractorKind.ZIP),
            ("archive.tar", ExtractorKind.TAR),
            ("archive.tar.gz", ExtractorKind.TAR),
            ("archive.tgz", ExtractorKind.TAR),
        ],
    )
    def test_extension_only(self, name: str, expected: ExtractorKind) -> None:
        assert detect_kind(filename=name) is expected

    def test_unknown_extension(self) -> None:
        assert (
            detect_kind(filename="weird.bin")
            is ExtractorKind.UNKNOWN
        )

    def test_empty_filename(self) -> None:
        assert detect_kind(filename="") is ExtractorKind.UNKNOWN


# ===========================================================================
# extract_text
# ===========================================================================


class TestExtractText:
    def test_text_basic(self) -> None:
        result = extract_text(ExtractorKind.TEXT, b"hello\nworld")
        assert "hello" in result.text
        assert "world" in result.text
        assert not result.degraded

    def test_text_empty(self) -> None:
        result = extract_text(ExtractorKind.TEXT, b"")
        assert result.text == ""
        assert not result.degraded

    def test_text_invalid_utf8_replaced(self) -> None:
        result = extract_text(
            ExtractorKind.TEXT, b"hello \xff world"
        )
        assert "hello" in result.text
        assert "\ufffd" in result.text

    def test_html_strips_tags_and_scripts(self) -> None:
        raw = (
            b"<html><head><title>T</title></head>"
            b"<body><p>Visible</p>"
            b"<script>evil()</script>"
            b"<style>p{color:red}</style>"
            b"</body></html>"
        )
        result = extract_text(ExtractorKind.HTML, raw)
        assert "Visible" in result.text
        assert "evil" not in result.text
        assert "color" not in result.text
        assert "T" not in result.text  # title in head is skipped

    def test_unknown_plaintext_passes(self) -> None:
        result = extract_text(
            ExtractorKind.UNKNOWN, b"just plain text"
        )
        assert "plain text" in result.text
        assert not result.degraded

    def test_unknown_control_bytes_degraded(self) -> None:
        result = extract_text(
            ExtractorKind.UNKNOWN, b"\x00\x01\x02" * 50
        )
        assert result.degraded
        assert result.text == ""
        assert result.error is not None

    def test_unknown_high_replacement_ratio_degraded(self) -> None:
        # Bytes that decode to replacement chars with high
        # frequency.
        data = b"\xff" * 200
        result = extract_text(ExtractorKind.UNKNOWN, data)
        assert result.degraded

    def test_archive_kind_rejected_by_text_extractor(self) -> None:
        result = extract_text(ExtractorKind.ZIP, b"PK\x03\x04")
        assert result.degraded
        assert "archive" in (result.error or "").lower()

    def test_pdf_without_pypdf_degrades(self) -> None:
        # Only run this check when pypdf IS absent; if it is
        # installed, this branch is exercised by the positive
        # test.
        pytest.importorskip  # noqa
        try:
            import pypdf  # noqa: F401
            pytest.skip("pypdf is installed -- positive path")
        except ImportError:
            pass
        result = extract_text(
            ExtractorKind.PDF, b"%PDF-1.7\nfake pdf"
        )
        assert result.degraded
        assert result.text == ""
        assert "pypdf" in (result.error or "").lower()


# ===========================================================================
# Archive
# ===========================================================================


def _make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_tar(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class TestExtractArchive:
    def test_zip_basic(self) -> None:
        data = _make_zip(
            {"a.txt": b"aaa", "sub/b.txt": b"bbb"}
        )
        result = extract_archive(ArchiveKind.ZIP, data)
        assert result.error is None
        assert not result.truncated
        names = {m.name for m in result.members}
        assert names == {"a.txt", "sub/b.txt"}
        for m in result.members:
            assert m.size == len(m.data)

    def test_tar_basic(self) -> None:
        data = _make_tar({"x.txt": b"xxx"})
        result = extract_archive(ArchiveKind.TAR, data)
        assert result.error is None
        assert len(result.members) == 1
        assert result.members[0].name == "x.txt"
        assert result.members[0].data == b"xxx"

    def test_zip_traversal_rejected(self) -> None:
        data = _make_zip({"../evil.txt": b"malicious"})
        result = extract_archive(ArchiveKind.ZIP, data)
        assert len(result.members) == 0
        assert result.skipped_members >= 1

    def test_tar_traversal_rejected(self) -> None:
        data = _make_tar({"../evil.txt": b"malicious"})
        result = extract_archive(ArchiveKind.TAR, data)
        assert len(result.members) == 0
        assert result.skipped_members >= 1

    def test_absolute_path_rejected(self) -> None:
        data = _make_zip({"/etc/passwd": b"nope"})
        result = extract_archive(ArchiveKind.ZIP, data)
        assert len(result.members) == 0

    def test_zip_backslash_normalized_to_safe_path(self) -> None:
        # ``zipfile.ZipFile.writestr`` normalizes "sub\\evil.txt"
        # to "sub/evil.txt" BEFORE writing, so the name we read
        # back is already safe -- a legitimate nested path, not
        # a traversal attempt. The extractor's backslash check
        # is defense-in-depth against a forged archive that
        # carries a literal '\' in its name bytes (which
        # ``zipfile`` would not produce but a malicious tool
        # could). We exercise the normalization path here and
        # verify the result is preserved as a safe nested name.
        data = _make_zip({"sub\\evil.txt": b"x"})
        result = extract_archive(ArchiveKind.ZIP, data)
        names = {m.name for m in result.members}
        assert names == {"sub/evil.txt"}
        assert result.skipped_members == 0

    def test_member_cap(self) -> None:
        data = _make_zip(
            {f"f{i}.txt": b"x" for i in range(20)}
        )
        result = extract_archive(
            ArchiveKind.ZIP, data, max_members=5
        )
        assert len(result.members) == 5
        assert result.truncated
        assert result.truncation_reason == "members"

    def test_member_bytes_cap(self) -> None:
        big = b"x" * (DEFAULT_MAX_MEMBER_BYTES + 100)
        data = _make_zip({"big.bin": big, "small.txt": b"ok"})
        result = extract_archive(ArchiveKind.ZIP, data)
        names = {m.name for m in result.members}
        assert "big.bin" not in names
        assert "small.txt" in names

    def test_total_bytes_cap(self) -> None:
        # Each member is under the per-member cap (default 5 MB)
        # but the running total exceeds a lowered total cap.
        # Using 4 MB x 3 = 12 MB total against max_total_bytes
        # 9 MB: first two fit (8 MB), third would push to 12 MB
        # -> truncated at the third member.
        chunk = b"x" * (4 * 1024 * 1024)  # 4 MB
        data = _make_zip(
            {"a.bin": chunk, "b.bin": chunk, "c.bin": chunk}
        )
        result = extract_archive(
            ArchiveKind.ZIP,
            data,
            max_total_bytes=9 * 1024 * 1024,
        )
        assert result.truncated
        assert result.truncation_reason == "total_bytes"
        assert len(result.members) == 2

    def test_empty_archive_data(self) -> None:
        result = extract_archive(ArchiveKind.ZIP, b"")
        assert result.error is not None
        assert len(result.members) == 0

    def test_invalid_zip(self) -> None:
        result = extract_archive(
            ArchiveKind.ZIP, b"not a zip file"
        )
        assert result.error is not None
        assert "invalid zip" in result.error.lower()

    def test_invalid_tar(self) -> None:
        result = extract_archive(
            ArchiveKind.TAR, b"not a tar file"
        )
        assert result.error is not None
        assert "invalid tar" in result.error.lower()


# ===========================================================================
# PDF inspection
# ===========================================================================


class TestPdfInspection:
    def test_unreadable_pdf(self) -> None:
        info = inspect_pdf(b"not a pdf")
        assert not info.readable
        assert info.page_count == 0

    def test_too_large_unreadable_returns_false(self) -> None:
        # Unreadable PDF -> is_pdf_too_large returns False so
        # the caller decides what to do with unreadable files.
        assert not is_pdf_too_large(b"not a pdf")

    def test_missing_pypdf_degrades(self) -> None:
        try:
            import pypdf  # noqa: F401
            pytest.skip("pypdf installed")
        except ImportError:
            pass
        info = inspect_pdf(b"%PDF-1.4\n")
        assert not info.readable
        assert "pypdf" in info.extra.get("error", "").lower()

    def test_default_page_cap_constant(self) -> None:
        # Sanity: the constant is exposed and positive.
        assert DEFAULT_MAX_PAGES > 0


# ===========================================================================
# extract_from_path (via a temp file)
# ===========================================================================


class TestExtractFromPath:
    def test_extract_text_file(self, tmp_path) -> None:
        from omweb.automation.knowledge.ingest.extract import (
            extract_from_path,
        )
        p = tmp_path / "hello.md"
        p.write_text("# Hi\n\nbody", encoding="utf-8")
        result = extract_from_path(p)
        assert "Hi" in result.text
        assert "body" in result.text
        assert not result.degraded

    def test_missing_file(self, tmp_path) -> None:
        from omweb.automation.knowledge.ingest.extract import (
            extract_from_path,
        )
        result = extract_from_path(tmp_path / "missing.txt")
        assert result.degraded
        assert result.error is not None


__all__: list[str] = []
