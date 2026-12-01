"""
backend\\peldrun\\llm\\__init__.py
PELDRUN Core LLM Module.
Exports universal client contracts, configuration models, and response structures.

Phase 1 — Unified Output Contract
---------------------------------
This package now also exports the multimodal output vocabulary:

  * ``LLMOutputPart``            — runtime output part (dataclass; may
                                   carry inline bytes before persist).
  * ``OutputContentPart``        — serializable output part (Pydantic;
                                   never carries bytes).
  * ``OutputPartType``           — discriminator for output parts.
  * Image validation utilities    — used by the Phase 3 storage layer.
"""

from peldrun.llm.client import (
    AsyncLLMClient,
    DeltaToolCall,
    LLMConfig,
    LLMResponse,
    StreamChunk,
    ToolCall,
    sanitize_tools_for_openai,
)

# Phase 1 — Unified Output Contract. Imported BEFORE the providers
# module to guarantee that `LLMOutputPart` is registered in the
# package namespace before `providers.openai_compat` triggers any
# transitive import that might reference it via `peldrun.llm`.
#
# `output_media.py` has NO runtime dependency on any other module in
# `peldrun.llm.*`, so this import order is safe.
from peldrun.llm.output_media import (
    DEFAULT_MAX_IMAGE_BYTES,
    MIN_IMAGE_BYTES,
    LLMOutputPart,
    ValidationResult,
    ValidationStatus,
    detect_image_mime,
    extract_image_dimensions,
    generate_safe_filename,
    infer_mime_from_filename,
    validate_image_bytes,
)

from peldrun.llm.providers.openai_compat import BaseLLMProvider, OpenAICompatProvider

# Phase 1 — persistence/wire form of output content parts. Kept
# distinct from ``LLMOutputPart`` (runtime form) on purpose: the
# schema layer never accepts inline bytes, so any attempt to
# persist a not-yet-committed image fails validation rather than
# silently leaking base64 into stored history.
from peldrun.llm.schema import OutputContentPart, OutputPartType

__all__ = [
    # Core client contracts (pre-Phase-1 surface, unchanged).
    "AsyncLLMClient",
    "BaseLLMProvider",
    "DeltaToolCall",
    "LLMConfig",
    "LLMResponse",
    "OpenAICompatProvider",
    "StreamChunk",
    "ToolCall",
    "sanitize_tools_for_openai",
    # Phase 1 — runtime output part (may carry bytes pre-persist).
    "LLMOutputPart",
    # Phase 1 — persistence/wire output part (never carries bytes).
    "OutputContentPart",
    "OutputPartType",
    # Phase 1 — image validation utilities, used by the Phase 3
    # storage layer and by tests.
    "DEFAULT_MAX_IMAGE_BYTES",
    "MIN_IMAGE_BYTES",
    "ValidationResult",
    "ValidationStatus",
    "detect_image_mime",
    "extract_image_dimensions",
    "generate_safe_filename",
    "infer_mime_from_filename",
    "validate_image_bytes",
]
