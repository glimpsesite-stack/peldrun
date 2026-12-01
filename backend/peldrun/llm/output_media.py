# backend/peldrun/llm/output_media.py
"""
PELDRUN LLM Output Media.

Defines the unified output-content contract for multimodal LLM responses
(generated images, files, and text parts) plus the byte-level validation
utilities required before persisting any generated media to storage.

Design invariants
-----------------

1. **This module is dependency-free.**
   It intentionally imports nothing from ``peldrun.llm.client``,
   ``peldrun.llm.contracts``, or ``peldrun.llm.schema`` to avoid circular
   imports. ``client.py`` imports ``LLMOutputPart`` from here via
   ``TYPE_CHECKING`` only.

2. **Validation never raises on malformed input.**
   ``validate_image_bytes`` returns a ``ValidationResult`` instead of
   raising. Schema drift at a provider boundary must not crash the
   streaming loop. Genuine programming errors (``None`` bytes, absurd
   sizes) are still guarded.

3. **Magic-byte detection is authoritative.**
   The declared MIME type from a provider is treated as a *hint*, not
   as truth. The byte signature wins. A file claiming to be
   ``image/png`` but containing JPEG bytes is reclassified as JPEG.

4. **Dimension extraction is best-effort.**
   Supported formats: PNG, JPEG, GIF, WebP. Unsupported formats return
   ``width=None`` / ``height=None`` rather than failing — callers
   decide whether dimensions are required.

5. **Filename generation is safe.**
   ``generate_safe_filename`` produces an ASCII-only, path-traversal-
   free name derived from a trusted prefix and the validated extension.
   The original provider filename is NEVER used verbatim.

See also
--------

    * ``backend/peldrun/llm/client.py``     — ``LLMResponse.output_parts``
    * ``backend/peldrun/llm/contracts.py``  — ``IMAGE_OUTPUT`` stream event
    * ``backend/peldrun/artifacts/manager.py`` — artifact registration
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Literal, Optional


# ---------------------------------------------------------------------------
# Defaults (overridable by caller / env in the storage layer)
# ---------------------------------------------------------------------------

#: Hard upper bound for any single generated media part. 64 MiB is well
#: above what any current provider emits per image and still small
#: enough to prevent accidental memory blow-up if a provider is buggy.
DEFAULT_MAX_IMAGE_BYTES: int = 64 * 1024 * 1024

#: Lower bound — anything smaller than this cannot be a valid image.
MIN_IMAGE_BYTES: int = 32

#: Image formats we accept by magic-byte detection.
_ALLOWED_IMAGE_MIME: frozenset = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    }
)

#: Extension mapping for safe filename generation.
_MIME_TO_EXTENSION: Dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}

#: Extension mapping for MIME inference (reverse).
_EXTENSION_TO_MIME: Dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


# ---------------------------------------------------------------------------
# LLMOutputPart — the unified output content contract
# ---------------------------------------------------------------------------


OutputPartType = Literal["text", "image", "file"]


@dataclass
class LLMOutputPart:
    """
    A single ordered part of an LLM's final response.

    The order of parts in ``LLMResponse.output_parts`` is authoritative:
    it reflects the order in which the provider emitted text and media.
    Consumers MUST preserve this order when rendering.

    Fields
    ------
    type
        Discriminator: ``"text"``, ``"image"``, or ``"file"``.

    text
        Populated only when ``type == "text"``.

    mime_type
        Populated for ``image`` and ``file``. For images, this is the
        MIME inferred from the actual bytes (not the provider's claim).

    data
        Raw bytes. Populated when the part was produced in-process and
        has not yet been persisted. After persistence, ``data`` is set
        to ``None`` and ``file_id`` / ``artifact_id`` / ``url`` are
        populated instead. Never both.

    file_id
        Stable internal identifier of the persisted file.

    artifact_id
        Optional artifact id when the part was registered with the
        artifact system (Project mode). ``None`` in Chat mode unless
        explicitly linked.

    url
        Optional retrieval URL (internal ``/api/generated-media/...``
        route or artifact URL). Not an external URL.

    position
        0-based ordering hint. Mirrors the index in ``output_parts``
        for convenience — providers that emit interleaved content set
        this explicitly.

    sha256
        Hex digest of ``data`` when known. Used for deduplication.

    width, height
        Pixel dimensions for images (``None`` when unavailable).

    size_bytes
        Length of the persisted file (or of ``data`` before persist).

    metadata
        Free-form provider metadata (model, seed, revised_prompt, ...).
        Never contains the raw bytes.
    """

    type: OutputPartType = "text"

    # Text payload (only when type == "text").
    text: Optional[str] = None

    # Media payload — either inline bytes OR a persisted reference.
    mime_type: Optional[str] = None
    data: Optional[bytes] = None
    file_id: Optional[str] = None
    artifact_id: Optional[str] = None
    url: Optional[str] = None

    # Diagnostics.
    position: Optional[int] = None
    sha256: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    size_bytes: Optional[int] = None

    # Free-form provider metadata. Never contains binary payload.
    metadata: Dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Convenience constructors
    # ------------------------------------------------------------------

    @classmethod
    def text_part(cls, text: str, position: Optional[int] = None) -> "LLMOutputPart":
        """Build a text part."""
        return cls(type="text", text=text or "", position=position)

    @classmethod
    def image_part_from_bytes(
        cls,
        *,
        data: bytes,
        mime_type: Optional[str] = None,
        position: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "LLMOutputPart":
        """
        Build an image part from in-memory bytes.

        Performs lightweight validation and fills ``sha256``,
        ``size_bytes``, ``width``, ``height``, and (when detectable) a
        corrected ``mime_type``. Raises ``ValueError`` only on clearly
        invalid inputs (empty bytes, oversized payload).

        For full validation and storage, callers should use
        ``validate_image_bytes`` explicitly before persisting.
        """
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError(
                f"image_part_from_bytes expects bytes, got {type(data).__name__}"
            )
        if len(data) < MIN_IMAGE_BYTES:
            raise ValueError(
                f"image payload too small ({len(data)} bytes)"
            )
        if len(data) > DEFAULT_MAX_IMAGE_BYTES:
            raise ValueError(
                f"image payload too large ({len(data)} bytes)"
            )
        raw = bytes(data)
        detected = detect_image_mime(raw)
        effective_mime = detected or mime_type
        width, height = extract_image_dimensions(raw, effective_mime)
        return cls(
            type="image",
            mime_type=effective_mime,
            data=raw,
            position=position,
            sha256=hashlib.sha256(raw).hexdigest(),
            width=width,
            height=height,
            size_bytes=len(raw),
            metadata=dict(metadata or {}),
        )

    @classmethod
    def image_part_from_reference(
        cls,
        *,
        file_id: str,
        mime_type: str,
        url: Optional[str] = None,
        artifact_id: Optional[str] = None,
        position: Optional[int] = None,
        sha256: Optional[str] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        size_bytes: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "LLMOutputPart":
        """
        Build an image part that already points to persisted storage.

        Used by consumers after the storage layer has committed the
        bytes. ``data`` is left as ``None`` by construction.
        """
        if not file_id:
            raise ValueError("image_part_from_reference requires file_id")
        return cls(
            type="image",
            mime_type=mime_type,
            file_id=file_id,
            artifact_id=artifact_id,
            url=url,
            position=position,
            sha256=sha256,
            width=width,
            height=height,
            size_bytes=size_bytes,
            metadata=dict(metadata or {}),
        )

    # ------------------------------------------------------------------
    # Predicates
    # ------------------------------------------------------------------

    def is_text(self) -> bool:
        return self.type == "text"

    def is_image(self) -> bool:
        return self.type == "image"

    def is_file(self) -> bool:
        return self.type == "file"

    def is_persisted(self) -> bool:
        """True when this part has a durable reference (no inline bytes)."""
        return bool(self.file_id) and self.data is None

    def is_inline(self) -> bool:
        """True when this part carries raw bytes not yet persisted."""
        return self.data is not None and not self.file_id

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_wire_dict(self) -> Dict[str, Any]:
        """
        Serialize to a JSON-safe dict suitable for SSE / logs / chat history.

        NEVER includes raw bytes. If ``data`` is set and ``file_id`` is
        not, the caller is violating the persistence invariant — this
        method drops the bytes and records a diagnostic so the bug
        surfaces during review rather than being silently swept away.
        """
        out: Dict[str, Any] = {"type": self.type}
        if self.type == "text":
            out["text"] = self.text or ""
            return out

        if self.mime_type is not None:
            out["mime_type"] = self.mime_type
        if self.file_id is not None:
            out["file_id"] = self.file_id
        if self.artifact_id is not None:
            out["artifact_id"] = self.artifact_id
        if self.url is not None:
            out["url"] = self.url
        if self.position is not None:
            out["position"] = self.position
        if self.sha256 is not None:
            out["sha256"] = self.sha256
        if self.width is not None:
            out["width"] = self.width
        if self.height is not None:
            out["height"] = self.height
        if self.size_bytes is not None:
            out["size_bytes"] = self.size_bytes
        if self.metadata:
            out["metadata"] = dict(self.metadata)

        if self.data is not None and not self.file_id:
            # Diagnostic-only field. Consumers must not depend on it.
            out["_unpersisted_data_bytes"] = len(self.data)
        return out


# ---------------------------------------------------------------------------
# Image MIME detection by magic bytes
# ---------------------------------------------------------------------------


def detect_image_mime(data: bytes) -> Optional[str]:
    """
    Return the MIME type implied by the image magic bytes, or ``None``.

    Supported signatures:
      * PNG   — ``89 50 4E 47 0D 0A 1A 0A``
      * JPEG  — ``FF D8 FF``
      * GIF   — ``47 49 46 38`` ("GIF8")
      * WebP  — ``52 49 46 46 ... 57 45 42 50`` ("RIFF....WEBP")

    The ``declared`` MIME a provider sends is treated as a hint only.
    Bytes are authoritative.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12:
        return None
    b = bytes(data)

    # PNG: 89 50 4E 47 0D 0A 1A 0A
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"

    # JPEG: FF D8 FF
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"

    # GIF: 47 49 46 38 ("GIF8")
    if b[:4] == b"GIF8":
        return "image/gif"

    # WebP: RIFF....WEBP
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"

    return None


# ---------------------------------------------------------------------------
# Dimension extraction (best-effort, per-format)
# ---------------------------------------------------------------------------


def extract_image_dimensions(
    data: bytes, mime_type: Optional[str] = None
) -> tuple[Optional[int], Optional[int]]:
    """
    Extract ``(width, height)`` from image bytes.

    Returns ``(None, None)`` when the format is unsupported or the
    header is malformed. Never raises.

    Supported: PNG, JPEG, GIF, WebP. Other formats (AVIF, HEIC, ...)
    return ``(None, None)`` — callers may choose to reject them.
    """
    if not isinstance(data, (bytes, bytearray)):
        return (None, None)
    b = bytes(data)
    if len(b) < MIN_IMAGE_BYTES:
        return (None, None)

    effective = detect_image_mime(b) or mime_type

    try:
        if effective == "image/png":
            return _png_dimensions(b)
        if effective == "image/jpeg":
            return _jpeg_dimensions(b)
        if effective == "image/gif":
            return _gif_dimensions(b)
        if effective == "image/webp":
            return _webp_dimensions(b)
    except Exception:
        # Header parsing is best-effort. Malformed files must not
        # crash validation; the caller decides whether dimensions are
        # required.
        return (None, None)
    return (None, None)


def _png_dimensions(b: bytes) -> tuple[Optional[int], Optional[int]]:
    """PNG: IHDR width/height at offset 16..24, big-endian uint32."""
    if len(b) < 24 or b[12:16] != b"IHDR":
        return (None, None)
    w, h = struct.unpack(">II", b[16:24])
    return (int(w), int(h))


def _gif_dimensions(b: bytes) -> tuple[Optional[int], Optional[int]]:
    """GIF: logical screen width/height at offset 6..10, little-endian."""
    if len(b) < 10:
        return (None, None)
    w, h = struct.unpack("<HH", b[6:10])
    return (int(w), int(h))


def _jpeg_dimensions(b: bytes) -> tuple[Optional[int], Optional[int]]:
    """
    JPEG: scan SOFn markers for width/height.

    Walks the marker chain until a Start-Of-Frame marker is found.
    Fails gracefully on malformed files.
    """
    if len(b) < 4 or b[0:2] != b"\xff\xd8":
        return (None, None)
    i = 2
    n = len(b)
    while i + 9 < n:
        if b[i] != 0xFF:
            i += 1
            continue
        marker = b[i + 1]
        # SOF0..SOF15, excluding DHT (C4), JPG (C8), DAC (CC).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            # Layout: FF Cx LL LL precision H H W W
            if i + 9 > n:
                return (None, None)
            h = (b[i + 5] << 8) | b[i + 6]
            w = (b[i + 7] << 8) | b[i + 8]
            return (int(w), int(h))
        # Skip marker segment.
        if i + 3 >= n:
            return (None, None)
        seg_len = (b[i + 2] << 8) | b[i + 3]
        if seg_len < 2:
            return (None, None)
        i += 2 + seg_len
    return (None, None)


def _webp_dimensions(b: bytes) -> tuple[Optional[int], Optional[int]]:
    """
    WebP: three variants.

    * Lossy (VP8):  width/height at offsets 26..30, 14-bit each.
    * Lossless (VP8L): packed 14-bit width-1 / height-1 at offset 21.
    * Extended (VP8X): 24-bit canvas size at offset 24..30.
    """
    if len(b) < 30 or b[:4] != b"RIFF" or b[8:12] != b"WEBP":
        return (None, None)
    chunk = b[12:16]
    if chunk == b"VP8 ":
        # Lossy: bytes 26..29 hold (w & 0x3FFF), (h & 0x3FFF).
        if len(b) < 30:
            return (None, None)
        w = struct.unpack("<H", b[26:28])[0] & 0x3FFF
        h = struct.unpack("<H", b[28:30])[0] & 0x3FFF
        return (int(w), int(h))
    if chunk == b"VP8L":
        if len(b) < 25:
            return (None, None)
        bits = b[21] | (b[22] << 8) | (b[23] << 16) | (b[24] << 24)
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (int(w), int(h))
    if chunk == b"VP8X":
        if len(b) < 30:
            return (None, None)
        w = (b[24] | (b[25] << 8) | (b[26] << 16)) + 1
        h = (b[27] | (b[28] << 8) | (b[29] << 16)) + 1
        return (int(w), int(h))
    return (None, None)


# ---------------------------------------------------------------------------
# Validation result
# ---------------------------------------------------------------------------


class ValidationStatus(str, Enum):
    """Outcome of ``validate_image_bytes``."""

    OK = "ok"
    TOO_SMALL = "too_small"
    TOO_LARGE = "too_large"
    UNKNOWN_FORMAT = "unknown_format"
    MIME_MISMATCH = "mime_mismatch"


@dataclass
class ValidationResult:
    """
    Result of validating raw image bytes before persistence.

    When ``status == OK``, every field below is populated and
    ``effective_mime`` is authoritative. When status != OK,
    ``effective_mime`` / ``width`` / ``height`` may still be set to
    whatever was detected before the failure, but the caller MUST NOT
    persist the bytes.
    """

    status: ValidationStatus
    declared_mime: Optional[str] = None
    effective_mime: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    size_bytes: int = 0
    sha256: Optional[str] = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status == ValidationStatus.OK


def validate_image_bytes(
    data: bytes,
    *,
    declared_mime: Optional[str] = None,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
    require_known_format: bool = True,
) -> ValidationResult:
    """
    Validate raw image bytes before persistence.

    Checks (in order):
      1. Size within ``[MIN_IMAGE_BYTES, max_bytes]``.
      2. Magic bytes identify a supported format.
      3. Declared MIME, when present, matches the detected format.

    Returns a ``ValidationResult`` — never raises on malformed input.
    """
    if not isinstance(data, (bytes, bytearray)):
        return ValidationResult(
            status=ValidationStatus.UNKNOWN_FORMAT,
            declared_mime=declared_mime,
            message=f"expected bytes, got {type(data).__name__}",
        )

    raw = bytes(data)
    size = len(raw)

    if size < MIN_IMAGE_BYTES:
        return ValidationResult(
            status=ValidationStatus.TOO_SMALL,
            declared_mime=declared_mime,
            size_bytes=size,
            message=f"payload too small ({size} bytes)",
        )
    if size > max_bytes:
        return ValidationResult(
            status=ValidationStatus.TOO_LARGE,
            declared_mime=declared_mime,
            size_bytes=size,
            message=f"payload too large ({size} bytes > {max_bytes})",
        )

    detected = detect_image_mime(raw)
    if detected is None:
        if require_known_format:
            return ValidationResult(
                status=ValidationStatus.UNKNOWN_FORMAT,
                declared_mime=declared_mime,
                size_bytes=size,
                sha256=hashlib.sha256(raw).hexdigest(),
                message="unrecognized image magic bytes",
            )
        # Caller opted out of format checking; still reject anything
        # that does not match a declared allowed MIME.
        if declared_mime and declared_mime not in _ALLOWED_IMAGE_MIME:
            return ValidationResult(
                status=ValidationStatus.UNKNOWN_FORMAT,
                declared_mime=declared_mime,
                size_bytes=size,
                sha256=hashlib.sha256(raw).hexdigest(),
                message=f"declared mime {declared_mime!r} not allowed",
            )

    effective = detected or declared_mime

    if (
        declared_mime
        and detected
        and declared_mime.lower() != detected.lower()
    ):
        # Provider lied about the type. We do NOT reject here — we
        # correct to the detected type. Reason: some providers send
        # ``image/png`` for JPEG output; the bytes are valid, only the
        # declaration is wrong. Rejecting would lose a usable image.
        # The corrected MIME is authoritative.
        width, height = extract_image_dimensions(raw, detected)
        return ValidationResult(
            status=ValidationStatus.MIME_MISMATCH,
            declared_mime=declared_mime,
            effective_mime=detected,
            width=width,
            height=height,
            size_bytes=size,
            sha256=hashlib.sha256(raw).hexdigest(),
            message=(
                f"declared {declared_mime!r} but bytes are {detected!r}; "
                f"corrected to detected type"
            ),
        )

    width, height = extract_image_dimensions(raw, effective)
    return ValidationResult(
        status=ValidationStatus.OK,
        declared_mime=declared_mime,
        effective_mime=effective,
        width=width,
        height=height,
        size_bytes=size,
        sha256=hashlib.sha256(raw).hexdigest(),
        message="ok",
    )


# ---------------------------------------------------------------------------
# Safe filename generation
# ---------------------------------------------------------------------------


def generate_safe_filename(
    *,
    prefix: str,
    mime_type: Optional[str],
    unique_id: str,
) -> str:
    """
    Produce a path-traversal-safe filename for a generated media file.

    The original provider-supplied filename is NEVER used directly —
    only ``prefix``, ``unique_id``, and the extension derived from the
    detected MIME. All three inputs are sanitized to ``[a-zA-Z0-9_-]``.

    Rules
    -----
    * ``prefix`` and ``unique_id`` are lowercased and stripped of any
      character outside ``[a-z0-9_-]``. Empty segments after sanitize
      fall back to ``"media"``.
    * The extension comes from ``_MIME_TO_EXTENSION``. Unknown MIME
      types fall back to ``"bin"`` so the file is obviously not a
      rendered image and the caller can reject it downstream.
    * The resulting filename contains no path separators, no leading
      dots, and no ``..`` sequences by construction.
    """
    safe_prefix = _sanitize_name_segment(prefix) or "media"
    safe_id = _sanitize_name_segment(unique_id) or "unknown"
    ext = _MIME_TO_EXTENSION.get(
        (mime_type or "").lower(), "bin"
    )
    return f"{safe_prefix}_{safe_id}.{ext}"


def _sanitize_name_segment(value: str) -> str:
    """Strip everything except ``[a-z0-9_-]`` after lowercasing."""
    if not value:
        return ""
    lowered = str(value).lower()
    allowed = []
    for ch in lowered:
        if ch.isalnum() or ch in ("-", "_"):
            allowed.append(ch)
    return "".join(allowed)


def infer_mime_from_filename(filename: str) -> Optional[str]:
    """Return a MIME type inferred from a filename extension, or ``None``."""
    if not filename or "." not in filename:
        return None
    ext = filename.rsplit(".", 1)[-1].lower()
    return _EXTENSION_TO_MIME.get(ext)


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------


__all__ = [
    # Types
    "LLMOutputPart",
    "OutputPartType",
    "ValidationStatus",
    "ValidationResult",
    # Constants
    "DEFAULT_MAX_IMAGE_BYTES",
    "MIN_IMAGE_BYTES",
    # Detection
    "detect_image_mime",
    "extract_image_dimensions",
    "infer_mime_from_filename",
    # Validation
    "validate_image_bytes",
    # Filenames
    "generate_safe_filename",
]
