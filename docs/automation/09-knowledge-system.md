# docs/automation/09-knowledge-system.md


# PELDRUN Automation — Knowledge System

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, `03-domain-model.md`, `04-database-schema.md`, `05-api-reference.md`, `06-workers.md`.

---

## Table of Contents

1. [What the Knowledge System Is](#1-what-the-knowledge-system-is)
2. [Why a Derived Index, Not a Second Knowledge Base](#2-why-a-derived-index-not-a-second-knowledge-base)
3. [The Three Layers](#3-the-three-layers)
4. [The Sync Pipeline](#4-the-sync-pipeline)
5. [The Ingest Pipeline](#5-the-ingest-pipeline)
6. [File Detection](#6-file-detection)
7. [Text Extraction](#7-text-extraction)
8. [Archive Extraction](#8-archive-extraction)
9. [PDF Handling](#9-pdf-handling)
10. [Text Chunking](#10-text-chunking)
11. [Arabic Text Normalization](#11-arabic-text-normalization)
12. [The FTS Index](#12-the-fts-index)
13. [Retrieval](#13-retrieval)
14. [The Knowledge Worker](#14-the-knowledge-worker)
15. [Integration with the Context Resolver](#15-integration-with-the-context-resolver)
16. [Provenance and Citations](#16-provenance-and-citations)
17. [Failure Modes and Recovery](#17-failure-modes-and-recovery)
18. [Extending the Knowledge System](#18-extending-the-knowledge-system)
19. [Troubleshooting](#19-troubleshooting)

---

## 1. What the Knowledge System Is

The Knowledge System turns **files on disk** into **retrievable text
chunks** that an AI step can reference.

### 1.1 The Source

The source is the operator's own knowledge files, which live at:

```
<workspace>/.peldrun/knowledge/
```

Where `<workspace>` is the project's workspace directory. This folder is
managed by the **existing PELDRUN project_knowledge router** — the
automation subsystem **never writes to it**.

**Files are user-managed.** They can be:

- Markdown (`.md`)
- Plain text (`.txt`)
- PDF (`.pdf`)
- HTML (`.html`)
- Office documents (`.docx`, `.xlsx`)
- Archives (`.zip`, `.tar`, `.tar.gz`)

### 1.2 The Derived Index

The automation subsystem builds a **derived index** from these files:

- It reads them.
- It extracts text.
- It chunks the text.
- It stores the chunks in SQLite (`knowledge_chunks`).
- It indexes the chunks in FTS5 (`knowledge_fts`).

**The index is derived, not authoritative.** If the automation DB is
deleted, the files remain intact. The index can be rebuilt from scratch.

### 1.3 The Consumer

The index is queried by workflow steps that need context. Specifically:

- The **context resolver** enumerates available files.
- The **workflow step** that assembles the AI prompt performs an FTS
  query for relevant chunks.
- The **provenance collector** records which chunks were used.

**The knowledge system does not call models.** It is a
read-and-index layer. The AI step is the consumer.

---

## 2. Why a Derived Index, Not a Second Knowledge Base

The plan (v2.0 §16) makes this explicit:

> "Knowledge Base: الملفات الحالية موجودة داخل مساحة المشروع في
> `.peldrun/knowledge`، وهناك Router للرفع والعرض. لكن هذا لا يعني وجود
> محرك استرجاع دلالي جاهز لهذه الملفات؛ لذلك سنبني فهرسًا مشتقًا خاصًا
> بالاسترجاع داخل Automation."

### 2.1 The Problem

PELDRUN's `project_knowledge` router handles:

- Uploading files (via `POST /api/projects/{id}/knowledge/files`)
- Listing files
- Deleting files

It does **not** handle:

- Text extraction from binary formats (PDF, DOCX)
- Chunking
- Full-text search
- Ranking

The chat system's knowledge integration does some of this via memory
indexing, but that index is scoped to chat sessions, not to automations.

### 2.2 The Solution

The automation subsystem builds its own **derived index**:

- **Not a copy of the files.** The files stay in `.peldrun/knowledge/`.
- **Not a second knowledge base.** The chunk store is derived; deleting
  it does not lose any user data.
- **Scoped to automation.** The index is in the automation DB, not the
  chat DB.
- **Rebuildable.** A full reindex is a matter of calling the sync
  worker; no data is lost.

### 2.3 The Consequences

**1. Automation DB deletion is safe.**

If the automation DB is lost, the operator:

1. Restarts the automation service.
2. The knowledge worker runs on startup.
3. The index is rebuilt from the files.

No files are lost. Some retrieval quality (e.g. cached chunk
boundaries) is lost, but the text is intact.

**2. Files are read, not modified.**

The automation subsystem never writes to `.peldrun/knowledge/`. If a file
needs updating, the operator uses the PELDRUN UI (or a text editor).

**3. The index is per-automation-DB, not per-project.**

If two automations belong to different projects, they have separate
indexes (in the same DB file, but with different `source_id` / `project_id`
values).

**4. The index is not queryable across automations.**

Each automation queries its own project's index. Cross-project retrieval
is not supported (and not needed for a single-user deployment).

### 2.4 What the Index Is NOT

- **Not a cache of file contents.** It stores extracted text, not raw
  bytes.
- **Not a vector database.** No embeddings are computed (today).
- **Not a document management system.** It does not manage file
  versions, permissions, or metadata beyond what the operator stores.
- **Not a semantic search engine.** It uses FTS5 (keyword-based) for
  retrieval. Semantic search would require embeddings (deferred).

---

## 3. The Three Layers

The knowledge system is layered:

```
┌────────────────────────────────────────────────────────────────┐
│  Layer 3: Retrieval                                            │
│                                                                 │
│  knowledge/retrieval/fts.py                                     │
│  - Query the FTS index                                          │
│  - Return ranked chunks with snippets                          │
│  - Caller (workflow step) uses chunks in the AI prompt         │
│                                                                 │
└──────────────────────────────┬─────────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────────┐
│  Layer 2: Index (storage)                                      │
│                                                                 │
│  SQLite tables:                                                 │
│  - knowledge_sources (one per project)                         │
│  - knowledge_docs (one per file)                                │
│  - knowledge_chunks (one per chunk)                             │
│  - knowledge_fts (FTS5 virtual table)                           │
│                                                                 │
└──────────────────────────────┬─────────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────────┐
│  Layer 1: Ingestion                                            │
│                                                                 │
│  knowledge/sync.py         - Orchestrates the sync pass        │
│  knowledge/ingest/pipeline - Per-document ingestion            │
│  knowledge/ingest/detect   - File type detection               │
│  knowledge/ingest/extract  - Text extraction                   │
│  knowledge/ingest/pdf      - PDF-specific inspection           │
│  knowledge/ingest/archive  - ZIP/TAR extraction                │
│  knowledge/chunking        - Text chunking                     │
│  knowledge/normalize_ar    - Arabic text normalization         │
│                                                                 │
└────────────────────────────────────────────────────────────────┘
```

**Layer responsibilities:**

| Layer | Depends on | Produces |
|---|---|---|
| **Ingestion** | Source files on disk | Chunks + doc metadata |
| **Index** | Ingestion output | Queryable rows in SQLite |
| **Retrieval** | Index | Ranked chunks with text |

**Layer boundaries are strict:**

- Ingestion writes to the index. It never queries it.
- Retrieval reads from the index. It never ingests.
- The index tables are the only shared state.

---

## 4. The Sync Pipeline

**File:** `knowledge/sync.py`
**Function:** `sync_project_knowledge(...)`
**Purpose:** Reconcile one project's index against the files on disk.

### 4.1 The Algorithm

```
Given project_id and workspace_path:
  1. Ensure knowledge_sources row exists (create if not).
  2. List all files under <workspace>/.peldrun/knowledge/.
  3. Load current docs from knowledge_docs.
  4. For each file on disk:
     a. If not readable → log error, continue.
     b. Ingest via ingest_document (checks hash, chunks, updates index).
     c. Track which files were seen.
  5. For each doc in DB not seen on disk:
     a. Delete doc's chunks.
     b. Delete doc's FTS rows.
     c. Delete doc row.
  6. Update knowledge_sources.last_synced_at.
  7. Return SyncResult summary.
```

**The entire pass is one transaction.** A crash mid-sync rolls back all
changes; the previous index state survives. The next sync retries from
scratch (with the same hash comparison; unchanged files are cheap).

### 4.2 The File Enumeration

Files are listed via the existing
`omweb.projects.project_prompting.list_knowledge_files` function. This
function:

- Scans `<workspace>/.peldrun/knowledge/` recursively.
- Returns entries as `{name, path, size}` dicts.
- Skips hidden files, backups, and temp files.
- Rejects path traversal.

The automation system reuses this enumeration (via lazy import). This
avoids duplicating the file listing logic and ensures consistent
behavior across PELDRUN subsystems.

### 4.3 The Hash Comparison

For each file:

1. Read the file's raw bytes.
2. Compute `sha256(raw_bytes)`.
3. Compare with `knowledge_docs.file_hash`.
4. If match → skip (no re-chunking).
5. If mismatch or doc not found → re-ingest.

**Why raw bytes, not normalized text:**

- Raw bytes are what changes when the operator edits the file.
- Normalized text could be identical for different raw content (e.g.
  whitespace-only changes).
- Re-ingesting on any raw change is the safe default.

**Performance:** Hashing is O(file size). For a 10 MB file, it takes
~10ms. For 100 files, the full scan takes ~1 second. This is
acceptable for a 30-minute interval worker.

### 4.4 The Delete Pass

Docs are deleted when:

- The file no longer exists on disk.
- The file was moved (different path).

**The delete sequence:**

1. `DELETE FROM knowledge_chunks WHERE doc_id = ?`
2. `DELETE FROM knowledge_fts WHERE doc_id = ?`
3. `DELETE FROM knowledge_docs WHERE id = ?`

**Why this order:** The FTS table is a virtual table with no foreign
keys. Deleting chunks first means the FTS rows have no matching chunks
(briefly), but the FTS rows themselves are then deleted explicitly.
Deleting the doc first would violate the FK from `knowledge_chunks`.

**Chunk IDs are preserved in FTS:** `knowledge_fts.chunk_id` matches
`knowledge_chunks.id`. This lets retrieval join from FTS back to chunks
if needed (though in practice, all the data needed is already in the
FTS row).

### 4.5 The Result DTO

```python
@dataclass(frozen=True, slots=True)
class SyncResult:
    source_id: str
    files_seen: int
    ingested: int
    skipped: int
    deleted: int
    errors: tuple[tuple[str, str], ...]
```

**Field semantics:**

| Field | Meaning |
|---|---|
| `source_id` | The `knowledge_sources.id` for this project |
| `files_seen` | Total files discovered on disk |
| `ingested` | Files newly ingested or re-indexed (hash changed) |
| `skipped` | Files whose hash was unchanged |
| `deleted` | Docs removed (files no longer on disk) |
| `errors` | `(file_path, error_message)` for files that failed |

### 4.6 The Failure Modes

| Failure | Behavior |
|---|---|
| Workspace doesn't exist | `list_knowledge_files` returns `[]`; no docs touched (they'd be deleted on a subsequent sync when files exist) |
| `list_knowledge_files` raises | Sync fails; transaction rolls back; next sync retries |
| A file fails to read | Logged in `errors`; other files proceed |
| A doc ingest fails | Logged in `errors`; other files proceed |
| DB error mid-sync | Whole pass rolls back; next sync retries |
| Two concurrent syncs | Second waits on SQLite writer lock; both succeed (idempotent) |

**The `errors` field is not an exception.** A sync can complete with
`errors=((path, "cannot read file"),)` and still have `ingested > 0`.
The operator sees both successes and failures.

**When to log an error:** The `errors` tuple is logged in the worker's
pass summary. A sync with errors is not a failed sync — it's a
partial sync.

---

## 5. The Ingest Pipeline

**File:** `knowledge/ingest/pipeline.py`
**Function:** `ingest_document(...)`
**Purpose:** Ingest one file into the index.

### 5.1 The Algorithm

```
Given source_id, project_id, file_path, content, modified_at, now_iso:
  1. Compute file_hash = sha256(content.encode('utf-8')).
  2. Look up existing doc by (source_id, file_path).
  3. If doc exists and hash matches:
     → Return IngestResult(skipped=True).
  4. Normalize content (Arabic-aware).
  5. Chunk the normalized text.
  6. Upsert the doc row (update hash/size/mtime, or insert new).
  7. Delete old chunks + FTS rows for this doc.
  8. Insert new chunks + FTS rows.
  9. Return IngestResult(chunks_inserted=N).
```

### 5.2 The Two-Phase Decision

**Phase 1: Hash check**

Before any heavy work, check if the file's content has changed. If not,
return immediately. This makes 99% of sync work cheap (just a hash
computation).

**Phase 2: Chunk + index**

Only if the content changed:

- Normalize text.
- Chunk.
- Delete old chunks.
- Insert new chunks.
- Insert FTS rows.

Both phases happen in the same transaction. If phase 2 fails, phase 1's
read is rolled back (there was no write, so nothing to roll back).

### 5.3 The Result DTO

```python
@dataclass(frozen=True, slots=True)
class IngestResult:
    doc_id: str
    chunks_inserted: int
    skipped: bool
```

**Semantics:**

- `skipped=True` → hash matched, no changes.
- `skipped=False` → re-ingested (new chunks inserted).
- `chunks_inserted` is always 0 when skipped.

### 5.4 The Delete-Then-Insert Order

When re-ingesting:

1. **Delete old chunks** — `DELETE FROM knowledge_chunks WHERE doc_id = ?`.
2. **Delete old FTS rows** — `DELETE FROM knowledge_fts WHERE doc_id = ?`.
3. **Insert new chunks** — `INSERT INTO knowledge_chunks ...`.
4. **Insert new FTS rows** — `INSERT INTO knowledge_fts ...`.

**Why delete-then-insert (not insert-then-delete):**

- If insert fails after delete, the old chunks are gone but the doc
  row still exists with the new hash. On retry, the hash matches, so
  no re-ingest. **The doc would be empty.**
- **Mitigation:** The entire operation is in one transaction. If insert
  fails, the transaction rolls back, restoring the old chunks.

**The worst case is transient:** A crash between delete and insert
within a single transaction leaves the DB in the pre-transaction state
(old chunks intact). The next sync retries.

### 5.5 The Empty Content Case

If `content` is empty or whitespace-only:

- `chunk_markdown` returns an empty list.
- `chunks_inserted = 0`.
- The doc row exists (with `file_size = len(raw_bytes)`, which may be >0
  if the file has whitespace or binary content).

**This is intentional.** A whitespace-only file is still a file. The
operator may have created it as a placeholder. The index records its
existence without any retrievable content.

### 5.6 The File Size Limit

Files larger than `_MAX_EXTRACT_CHARS * 4` bytes (~40 MB by default) are
rejected by the extractor (`extract_from_path`). The pipeline does not
enforce this limit directly — it relies on the extractor to return
`ExtractResult(text="", degraded=True, error="file is too large")`.

**The doc is still recorded** (with empty chunks) so the operator knows
the file exists. The error surfaces in the sync's `errors` tuple.

---

## 6. File Detection

**File:** `knowledge/ingest/detect.py`
**Function:** `detect_kind(...)`
**Purpose:** Decide which extractor handles a file.

### 6.1 The Detection Order

```
1. Magic bytes (if provided):
   - %PDF- → PDF
   - PK\x03\x04 → ZIP (disambiguate by extension: .docx → DOCX, .xlsx → XLSX, else ZIP)
   - \x1f\x8b → TAR

2. Extension fallback:
   - .txt, .md, .json, .py, ... → TEXT
   - .html, .htm → HTML
   - .pdf → PDF
   - .docx → DOCX
   - .xlsx → XLSX
   - .zip → ZIP
   - .tar, .tgz, .tar.gz → TAR

3. Default:
   - Unknown extension → UNKNOWN
```

### 6.2 The `ExtractorKind` Enum

| Value | Handled by |
|---|---|
| `TEXT` | `_extract_text` (UTF-8 decode) |
| `HTML` | `_extract_html` (text extraction via HTMLParser) |
| `PDF` | `_extract_pdf` (via pypdf) |
| `DOCX` | `_extract_docx` (via python-docx) |
| `XLSX` | `_extract_xlsx` (via openpyxl) |
| `ZIP` | `extract_archive` (recursive extraction) |
| `TAR` | `extract_archive` (recursive extraction) |
| `UNKNOWN` | `_extract_unknown` (best-effort text decode) |

### 6.3 Why Magic Bytes First

Extension can lie. A `.pdf` file might actually be a `.txt` file. A
`.txt` file might be a ZIP archive. Magic bytes tell the truth.

**The trade-off:** Magic sniffing requires reading the first few bytes
of the file. For the pipeline, this is cheap (the file is being read
anyway). For the sync pass, it's part of the read operation.

**When magic is ambiguous:** `.docx` and `.xlsx` are both ZIP archives.
Magic bytes alone say "ZIP." The extension disambiguates: `.docx` →
DOCX extractor, `.xlsx` → XLSX extractor, no extension → generic ZIP
extractor (extract as archive).

### 6.4 Why Extension Fallback

Some files have no recognizable magic bytes (e.g. plain text). Extension
is the only signal.

**Extension is normalized:** `.MD` and `.md` map to the same extractor.
The path is lowercased before checking.

### 6.5 The Unknown Kind

A file with no magic and no known extension returns `UNKNOWN`. The
`_extract_unknown` function:

1. Attempts UTF-8 decode.
2. Computes the replacement-character ratio.
3. If > 5% replacement chars, marks `degraded=True` (likely binary).
4. If `degraded`, returns empty text.
5. Otherwise, returns the decoded text.

**The threshold (5%)** is heuristic. It catches obvious binaries (e.g.
images with some text-like bytes) while allowing text files with minor
encoding issues.

### 6.6 The `detect_kind` API

```python
def detect_kind(*, filename: str, head_bytes: bytes | None = None) -> ExtractorKind:
    ...
```

**Two modes:**

- **With `head_bytes`:** Uses magic bytes first.
- **Without `head_bytes`:** Uses extension only.

The pipeline calls `detect_kind(filename=name, head_bytes=first_8k)`
when the file is being read (`extract_from_path`). For files that are
already in memory (e.g. archive members), the caller passes the bytes.

---

## 7. Text Extraction

**File:** `knowledge/ingest/extract.py`
**Functions:** `extract_text`, `extract_from_path`
**Purpose:** Convert file bytes to plain text.

### 7.1 The Contract

Every extractor:

- **Returns `ExtractResult`** (never raises on file content).
- **Preserves paragraph structure** where possible (newlines).
- **Never returns bytes** (always `str`).
- **Reports degradation** via `ExtractResult.degraded`.

### 7.2 The `ExtractResult` DTO

```python
@dataclass(frozen=True, slots=True)
class ExtractResult:
    text: str
    degraded: bool = False
    error: str | None = None
```

| Field | Meaning |
|---|---|
| `text` | The extracted text (may be empty) |
| `degraded` | True when extraction used a fallback path |
| `error` | Human-readable reason (when degraded) |

**The pipeline ignores `degraded` and `error`** — it stores whatever text
is available. The caller (sync worker) can log the error if desired.

**Why degrade instead of raise:** A corrupt PDF should not fail the whole
sync. Recording the doc with empty text is better than aborting.

### 7.3 The Extractors

#### Text

```python
def _extract_text(data: bytes) -> ExtractResult:
    text = data.decode("utf-8", errors="replace")
    return ExtractResult(text=normalize_unicode(text))
```

**Decode with `errors="replace"`:** Invalid UTF-8 bytes become
`\ufffd` (replacement character). The text is still usable for
retrieval; the operator sees the replacement chars in snippets.

#### HTML

```python
def _extract_html(data: bytes) -> ExtractResult:
    raw = data.decode("utf-8", errors="replace")
    parser = _TextHTMLParser()
    parser.feed(raw)
    return ExtractResult(text=normalize_unicode(parser.get_text()))
```

**`_TextHTMLParser`** collects text content, skips:
- `<script>` bodies
- `<style>` bodies
- `<svg>` inlines
- `<head>` (title, meta, link)

**On parser failure:** Falls back to `strip_html` (regex-based) with
`degraded=True`.

#### PDF

```python
def _extract_pdf(data: bytes) -> ExtractResult:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    parts = [page.extract_text() for page in reader.pages if page.extract_text()]
    return ExtractResult(text=normalize_unicode("\n\n".join(parts)))
```

**Missing pypdf:** Returns `degraded=True` with a message telling the
operator to install pypdf.

**Corrupt PDF:** Returns `degraded=True` with the pypdf error.

#### DOCX

```python
def _extract_docx(data: bytes) -> ExtractResult:
    from docx import Document
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    return ExtractResult(text=normalize_unicode("\n\n".join(parts)))
```

**Missing python-docx:** `degraded=True`.

**Corrupt DOCX:** `degraded=True`.

#### XLSX

```python
def _extract_xlsx(data: bytes) -> ExtractResult:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts = []
    for sheet in wb.worksheets:
        parts.append(f"# Sheet: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            line = "\t".join(str(c) for c in row if c is not None)
            if line.strip():
                parts.append(line)
    return ExtractResult(text=normalize_unicode("\n".join(parts)))
```

**Cell format:** Tab-separated. First row of each sheet is a comment
`# Sheet: <name>`. Empty cells are skipped.

**Missing openpyxl:** `degraded=True`.

#### Unknown

```python
def _extract_unknown(data: bytes) -> ExtractResult:
    text = data.decode("utf-8", errors="replace")
    if not text:
        return ExtractResult(text="")
    replacement_ratio = text.count("\ufffd") / len(text)
    if replacement_ratio > 0.05:
        return ExtractResult(text="", degraded=True, error="binary content")
    normalized = normalize_unicode(text)
    if not normalized.strip() and text.strip():
        return ExtractResult(text="", degraded=True, error="binary after sanitization")
    return ExtractResult(text=normalized)
```

**Two degradation signals:**

1. **>5% replacement chars** — clearly binary (e.g. image data).
2. **Sanitization strips everything** — the text was all control bytes
   (e.g. `\x00\x01\x02`).

Both indicate the file is not text. The doc is still recorded (with empty
text) so the operator sees the file exists.

### 7.4 The `extract_from_path` Wrapper

```python
def extract_from_path(path: Path | str) -> ExtractResult:
    with path.open("rb") as fh:
        head = fh.read(8192)
        kind = detect_kind(filename=path.name, head_bytes=head)
        fh.seek(0)
        if path.stat().st_size > _MAX_EXTRACT_CHARS * 4:
            return ExtractResult(text="", degraded=True, error="file too large")
        data = fh.read()
    return extract_text(kind, data)
```

**`_MAX_EXTRACT_CHARS * 4`** = 40 MB (assuming 4-byte UTF-8 max). Files
larger than this are rejected before loading into memory.

**`head` reading:** 8 KB is enough for magic byte detection. This is
smaller than most files, so it's cheap.

### 7.5 The Extraction Summary Table

| Kind | Requires | Extraction | Degraded when |
|---|---|---|---|
| TEXT | — | UTF-8 decode | Never (replaces bad bytes) |
| HTML | — | HTMLParser text | Parser fails |
| PDF | `pypdf` | pypdf text extraction | Missing dep / corrupt |
| DOCX | `python-docx` | paragraph text | Missing dep / corrupt |
| XLSX | `openpyxl` | cell text | Missing dep / corrupt |
| ZIP/TAR | — | Not handled here | N/A (use archive extractor) |
| UNKNOWN | — | Best-effort text | Binary detection |

---

## 8. Archive Extraction

**File:** `knowledge/ingest/archive.py`
**Functions:** `extract_archive`, `ArchiveMember`, `ArchiveExtractResult`
**Purpose:** Safely extract ZIP and TAR archives for recursive ingestion.

### 8.1 The Threat Model

Archives are the classic source of three attacks:

1. **Zip bombs** — tiny archive that expands to gigabytes.
2. **Path traversal** — member with `../etc/passwd` writes outside the
   target directory.
3. **Symlinks** — member that points to a sensitive file.

The extractor defeats all three by:

1. **Caps** — max members, max member bytes, max total bytes.
2. **In-memory extraction** — nothing is written to disk, so traversal
   and symlinks cannot affect the filesystem.
3. **Path validation** — even in memory, member names are checked for
   `..`, `\`, and absolute paths.

### 8.2 The Caps

```python
DEFAULT_MAX_MEMBERS = 200
DEFAULT_MAX_MEMBER_BYTES = 5_000_000   # 5 MB per member
DEFAULT_MAX_TOTAL_BYTES = 50_000_000   # 50 MB total
```

**These are the defaults.** Callers can override per-call.

**Why these values:**

- **200 members:** A realistic archive (source code, docs) rarely
  exceeds this. Larger archives are usually data dumps.
- **5 MB per member:** A single text document (manual, contract) rarely
  exceeds this. Larger members are usually images/PDFs.
- **50 MB total:** Enough for a comprehensive knowledge package. Anything
  more is likely overkill.

**Behavior on cap hit:**

- Truncated: `truncated=True, truncation_reason="members"|"member_bytes"|"total_bytes"`.
- Members extracted so far are returned.
- Remaining members are silently skipped.

**The operator sees:** The doc gets the extracted text (partial). A
warning is logged.

### 8.3 The Path Validation

```python
def _is_safe_member_name(name: str) -> bool:
    if not name or not name.strip():
        return False
    if "\\" in name or name.startswith("/"):
        return False
    segments = name.split("/")
    if any(seg == ".." for seg in segments):
        return False
    return True
```

**Rejects:**

- Empty names.
- Backslash separators (Windows-style paths).
- Absolute paths (`/etc/passwd`).
- Traversal (`../something`).
- Hidden paths are allowed (`.gitignore` is a valid member name).

**Why validate in memory:** Even though the extractor never writes to
disk, a malicious name like `../../../etc/passwd` is a signal that the
archive is not a legitimate package. Skipping such members is defensive.

### 8.4 The Extraction Result

```python
@dataclass(frozen=True, slots=True)
class ArchiveExtractResult:
    members: tuple[ArchiveMember, ...]
    truncated: bool = False
    truncation_reason: str | None = None
    skipped_members: int = 0
    error: str | None = None
```

**Semantics:**

- `members` — successfully extracted (name, bytes, size).
- `truncated` — true when a cap was hit.
- `truncation_reason` — which cap.
- `skipped_members` — count of members dropped (bad name, oversize, etc.).
- `error` — set when the archive itself is unreadable.

**A result with `error != None`** means the archive failed to open. A
result with `truncated=True` means the archive opened but was too big.

### 8.5 The Recursive Ingestion

The pipeline does not recurse into archives automatically. The sync
function (`sync_project_knowledge`) treats a ZIP as a single doc:

1. Extract the ZIP.
2. Concatenate the extracted member texts.
3. Ingest the concatenated text as one doc.

**Consequence:** An archive with 50 PDF files becomes one doc with
concatenated text. Individual files are not separately retrievable.

**Why not recurse:** Recursion adds complexity (depth limits, cycle
detection). For the current use case (knowledge files are usually
individual documents), the trade-off is not worth it.

**Future enhancement:** Recursive ingestion with per-member docs. Each
member becomes its own `knowledge_doc`, individually searchable. This is
planned but not implemented.

### 8.6 The TAR Support

TAR archives are handled via `tarfile.open(fileobj=io.BytesIO(data),
mode="r:*")`. The `mode="r:*"` auto-detects gzip, bz2, and xz
compression.

**Gzip-compressed TAR (`.tar.gz` / `.tgz`) is supported.** The magic
byte `\x1f\x8b` identifies gzip, and `tarfile` decompresses transparently.

**What's rejected:**

- Symlinks — `info.isfile()` returns `False` for links; they are skipped.
- Hardlinks — same.
- Device files — same.
- Sparse files — treated as regular files (extracted as bytes).

### 8.7 The ZIP `/` vs `\` Normalization

`zipfile.ZipFile.writestr("sub\\evil.txt", data)` normalizes `\` to `/`
**before writing**. So the member we read back is `sub/evil.txt` (safe).

**A malicious ZIP writer** could forge a member with a literal `\`. The
`_is_safe_member_name` check rejects it.

**Test case:** `test_zip_backslash_normalized_to_safe_path` verifies the
normalization.

---

## 9. PDF Handling

**File:** `knowledge/ingest/pdf.py`
**Functions:** `inspect_pdf`, `is_pdf_too_large`, `PdfInfo`
**Purpose:** Introspect PDFs before extraction.

### 9.1 Why Inspection

Before extracting text from a PDF, we want to know:

- Is it readable?
- How many pages?
- Is it encrypted?
- What's the title / author?

**Rationale:**

- **Page count:** A 5000-page manual is not worth indexing (the chunker
  would produce thousands of chunks; retrieval quality degrades).
- **Encryption:** An encrypted PDF (password-protected) cannot be
  extracted. Better to skip it than to fail.
- **Metadata:** Title and author are useful for the doc's display.

### 9.2 The `PdfInfo` DTO

```python
@dataclass(frozen=True, slots=True)
class PdfInfo:
    page_count: int
    is_encrypted: bool = False
    title: str | None = None
    author: str | None = None
    readable: bool = True
    extra: dict[str, str] = field(default_factory=dict)
```

### 9.3 The `inspect_pdf` Function

```python
def inspect_pdf(data: bytes) -> PdfInfo:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        return PdfInfo(page_count=0, readable=False, extra={"error": str(exc)})

    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            return PdfInfo(page_count=0, is_encrypted=True, readable=False)

    page_count = len(reader.pages)
    title = reader.metadata.get("/Title")
    author = reader.metadata.get("/Author")
    return PdfInfo(page_count=page_count, is_encrypted=False, title=title, author=author, readable=True)
```

**Behavior:**

- Missing `pypdf` → `readable=False` with explanatory error.
- Corrupt PDF → `readable=False` with the exception message.
- Encrypted with empty password → decrypts transparently.
- Encrypted with real password → `readable=False`.

### 9.4 The `is_pdf_too_large` Function

```python
def is_pdf_too_large(data: bytes, *, max_pages: int = DEFAULT_MAX_PAGES) -> bool:
    info = inspect_pdf(data)
    if not info.readable:
        return False
    return info.page_count > max_pages
```

**Return `False` for unreadable PDFs.** The caller decides whether to
accept them. A 0-page unreadable PDF is not "too large" — it's
"unreadable", a different condition.

**`DEFAULT_MAX_PAGES = 500`.** Larger PDFs are usually scans (images)
that would need OCR (not implemented) and would produce poor text
extraction anyway.

### 9.5 The Integration with Extract

The pipeline does NOT call `inspect_pdf` directly. The extractor
(`_extract_pdf`) simply extracts text page by page. If a page's text is
empty (e.g. image-only page), it is skipped.

**The inspection functions are available for:**

- Manual operator checks (e.g. a debug tool).
- Future optimizations (e.g. "skip PDFs with >500 pages").
- UI display (show page count before ingestion).

---

## 10. Text Chunking

**File:** `knowledge/chunking.py`
**Function:** `chunk_markdown(...)`
**Purpose:** Split text into retrievable chunks.

### 10.1 The Chunk Shape

```python
@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    heading: str | None
    content: str
    char_count: int
```

| Field | Purpose |
|---|---|
| `index` | Position within the doc (0-indexed) |
| `heading` | The nearest heading (for context) |
| `content` | The chunk's text |
| `char_count` | Character count (for token estimation) |

### 10.2 The Chunking Algorithm

```
1. Parse the text into sections by Markdown headings (# / ## / ###).
2. For each section:
   a. If the section is short (< target_chars), keep as one chunk.
   b. If longer, split by paragraphs (blank line separated).
   c. If a paragraph is still too long, split by sentences.
   d. If a sentence is still too long, hard-split at target_chars.
3. Ensure no chunk is too small (< min_chars) by merging with neighbor.
4. Return the ordered list of chunks.
```

**Default `target_chars = 1200`** (roughly 200-300 tokens for English,
300-400 for Arabic due to character density).

### 10.3 Why Heading-Aware

The nearest heading provides context. When a chunk is retrieved, the
caller sees:

```
Section: "Pricing"
Chunk: "Basic plan: $10/month. Pro plan: $50/month."
```

**Without headings**, the same chunk would be:

```
Chunk: "Basic plan: $10/month. Pro plan: $50/month."
```

The heading is essential for understanding what the chunk is about.

### 10.4 Why Not Semantic Chunks

Semantic chunking (using embeddings to find natural boundaries) is
deferred. Rationale:

- **No embeddings today.** Computing embeddings requires a model that
  is not integrated into ingestion.
- **Markdown headings are already semantic.** For 90% of files, the
  author's headings are natural boundaries.
- **FTS5 works well with fixed chunks.** Keyword search does not need
  semantic boundaries.

**When semantic chunking lands:** A future phase will replace the
heading-based chunker with an embedding-based chunker for files with
poor structure (e.g. long PDFs without headings). The `Chunk` DTO and
the storage schema will not change.

### 10.5 The Section Parser

A "section" starts at a Markdown heading:

```markdown
# Main Title

Paragraph 1 of main.

## Section A

Paragraph 1 of section A.

### Subsection A.1

Paragraph 1 of sub.

## Section B

Paragraph 1 of section B.
```

Sections:

- `Main Title` (contains "Paragraph 1 of main" + Subsection A.1)
- `Section A` (contains Subsection A.1)
- `Subsection A.1` (contains "Paragraph 1 of sub")
- `Section B` (contains "Paragraph 1 of section B")

**Note:** Sections nest. A chunk in a subsection inherits the
subsection's heading (not the parent's).

### 10.6 The Paragraph Splitter

Within a section, paragraphs are separated by **blank lines** (two or
more newlines). Single newlines are line wraps, not paragraph breaks.

**Example:**

```
This is a long paragraph
that wraps across lines.

This is another paragraph.
```

→ Two paragraphs.

### 10.7 The Sentence Splitter

If a paragraph exceeds `target_chars`, split by sentence boundaries:

- `. ` (period + space)
- `? ` (question + space)
- `! ` (exclamation + space)
- `。` (CJK period)
- `؟` (Arabic question mark)

**Not a full NLP tokenizer.** The heuristic works for 95% of text. Bad
splits (e.g. in "Dr. Smith") are rare and produce slightly-suboptimal
chunks, not retrieval failures.

### 10.8 The Hard Split

If a single sentence exceeds `target_chars` (rare, usually URLs or
code), hard-split at exactly `target_chars` bytes. This ensures no chunk
exceeds the token budget for the AI prompt.

**Why bytes, not characters:** Multibyte characters (Arabic, CJK) count
as 2-3 bytes each. Splitting by character count could produce chunks
that are 3x the byte budget.

### 10.9 The Minimum Chunk Size

Chunks smaller than `min_chars` (default 100) are merged with the
neighbor. Rationale:

- A chunk of 20 characters produces poor retrieval results (not enough
  keywords to match).
- Merging with the neighbor keeps the content together.

**Exception:** If the last chunk is small and there is no neighbor, it
remains as-is.

### 10.10 The Output

The function returns `list[Chunk]`. Chunks are ordered by `index`. Each
chunk has a `heading` (possibly `None` if the file has no headings).

**Empty content:** Returns `[]` (no chunks). The doc is still indexed
(see §5.5).

---

## 11. Arabic Text Normalization

**File:** `knowledge/normalize_ar.py`
**Function:** `normalize_arabic(...)`
**Purpose:** Normalize Arabic text for consistent FTS matching.

### 11.1 The Problem

Arabic text has many variant spellings that are semantically identical:

- **Alef variants:** `أ`, `إ`, `آ`, `ا` are often used interchangeably.
- **Tatweel:** `ـ` is a decorative extension with no meaning.
- **Diacritics:** Fatha, damma, kasra, shadda, etc. are often omitted.
- **Ya/Alef Maqsura:** `ي` and `ى` are sometimes confused.
- **Teh Marbuta:** `ة` and `ه` are sometimes confused.

**Without normalization:** A search for "كتاب" (book) would not match
"كِتَاب" (with diacritics) or "كتب" (with a different alef).

### 11.2 The Normalization Steps

```python
def normalize_arabic(text: str) -> str:
    # 1. Remove tatweel
    text = text.replace("\u0640", "")

    # 2. Normalize alef variants to plain alef
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")

    # 3. Normalize alef maqsura to ya
    text = text.replace("ى", "ي")

    # 4. Normalize teh marbuta to heh
    text = text.replace("ة", "ه")

    # 5. Remove diacritics
    for diacritic in _ARABIC_DIACRITICS:
        text = text.replace(diacritic, "")

    return text
```

**The `_ARABIC_DIACRITICS` set:** `\u064b` through `\u065f` (fathatan,
dammatan, kasratan, fatha, damma, kasra, shadda, sukun, and combinations).

### 11.3 The Non-Arabic Text

The function does not modify non-Arabic text. It is safe to call on any
string:

- English text is unchanged.
- Numbers are unchanged.
- Punctuation is unchanged.

### 11.4 The Round-Trip

**Normalization is lossy.** The original text (with diacritics) cannot
be recovered from the normalized text.

**Consequences:**

- The stored `knowledge_chunks.content` is normalized, not original.
- The chunk text is what the AI sees.
- The operator sees the normalized text in the UI (if displaying chunks).

**Is this acceptable?** Yes. Normalized Arabic is still readable — the
diacritics are optional in Modern Standard Arabic. Removing them makes
search work better, at the cost of some typographic aesthetics.

**Alternative:** Store both normalized (for search) and original (for
display). This doubles the storage. Not implemented today.

### 11.5 The FTS5 Tokenizer

FTS5 uses `unicode61` with `remove_diacritics 2` as the tokenizer:

```sql
CREATE VIRTUAL TABLE knowledge_fts USING fts5(
    chunk_id UNINDEXED,
    doc_id UNINDEXED,
    source_id UNINDEXED,
    project_id UNINDEXED,
    heading,
    content,
    tokenize='unicode61 remove_diacritics 2'
);
```

**`unicode61`:** Unicode-aware tokenization. Splits on non-alphanumeric
boundaries. Handles most languages.

**`remove_diacritics 2`:** Removes combining diacritics during
tokenization. This is a **second layer** of normalization — the first
is `normalize_arabic` (which we apply before storage).

**Why both:** `remove_diacritics 2` handles Latin-script diacritics
(e.g. café → cafe). `normalize_arabic` handles Arabic-specific
normalization (alef variants, teh marbuta). Together, they produce
consistent tokens.

### 11.6 The Search-Query Normalization

The search side must apply the **same normalization** as the indexing
side. Otherwise, a normalized index would not match a non-normalized
query.

**Implementation:** `knowledge/retrieval/fts.py` calls
`normalize_arabic` on the query before constructing the FTS5 query.

**Consequence:** The caller can pass raw Arabic text. The FTS layer
handles normalization.

---

## 12. The FTS Index

**Table:** `knowledge_fts`
**Type:** FTS5 virtual table
**Purpose:** Keyword search over chunks.

### 12.1 The Schema

```sql
CREATE VIRTUAL TABLE knowledge_fts USING fts5(
    chunk_id UNINDEXED,         -- FK to knowledge_chunks.id
    doc_id UNINDEXED,           -- FK to knowledge_docs.id
    source_id UNINDEXED,        -- FK to knowledge_sources.id
    project_id UNINDEXED,       -- Project scope
    heading,                    -- Indexed text
    content,                    -- Indexed text
    tokenize='unicode61 remove_diacritics 2'
);
```

**Indexed columns:** `heading`, `content`.

**Unindexed columns:** `chunk_id`, `doc_id`, `source_id`, `project_id`.

**Why unindexed columns:** They are carried for query joins and
filtering. FTS5 does not index them, but they are stored in the FTS
table, so a single SELECT returns everything needed for retrieval.

**Consequence:** Retrieval is JOIN-free. The FTS row has everything the
caller needs:

- Chunk ID (for provenance).
- Doc ID (for the source document).
- Project ID (for scope verification).
- Heading + content (for the AI prompt).

### 12.2 The Insert Operation

```sql
INSERT INTO knowledge_fts
    (chunk_id, doc_id, source_id, project_id, heading, content)
VALUES
    (:chunk_id, :doc_id, :source_id, :project_id, :heading, :content);
```

**Called by:** `ingest_document` for each chunk.

**`heading` may be empty:** `heading or ""` is used, never `None`.

### 12.3 The Delete Operation

```sql
DELETE FROM knowledge_fts WHERE doc_id = :doc_id;
```

**Called by:**

- `ingest_document` when re-ingesting (before insert).
- `sync_project_knowledge` when a file is removed from disk.

**Why delete by `doc_id`:** All chunks of a doc share the same
`doc_id`. Deleting by doc removes all its chunks in one statement.

### 12.4 The Query

The FTS query is built by `knowledge/retrieval/fts.py`:

```python
def search_chunks(
    *,
    session: AsyncSession,
    project_id: str,
    query: str,
    limit: int = 10,
) -> list[ChunkResult]:
    normalized_query = normalize_arabic(query)
    fts_query = _build_fts_query(normalized_query)

    stmt = text("""
        SELECT
            kf.chunk_id,
            kf.doc_id,
            kf.heading,
            snippet(knowledge_fts, 5, '[[', ']]', '...', 32) AS snippet,
            bm25(knowledge_fts) AS rank_score
        FROM knowledge_fts kf
        WHERE knowledge_fts MATCH :fts_query
          AND kf.project_id = :project_id
        ORDER BY rank_score ASC
        LIMIT :limit
    """)

    rows = await session.execute(stmt, {
        "fts_query": fts_query,
        "project_id": project_id,
        "limit": limit,
    })
    return [_row_to_chunk_result(row) for row in rows]
```

### 12.5 The FTS Query Builder

```python
def _build_fts_query(normalized: str) -> str:
    terms = normalized.split()
    # Quote each term to prevent FTS5 operator injection
    quoted = [f'"{term}"' for term in terms if term]
    return " OR ".join(quoted)
```

**Why OR:** Any term matching is a candidate. The `bm25` ranking then
sorts by relevance. A tighter operator (AND) would miss partial matches.

**Why quote each term:**

- FTS5 treats `-`, `*`, `"` as operators. A query like `"state-of-the-art"`
  would be parsed as `state AND NOT of AND NOT the AND NOT art` without
  quoting.
- Quoting forces literal matching.

**Why OR-join:** A multi-word query like "pricing plan" becomes
`"pricing" OR "plan"`. Any chunk containing either term is a candidate.
The ranking determines which is most relevant.

### 12.6 The Snippet Function

FTS5's `snippet()` function returns a fragment of the matched text with
match markers:

```sql
snippet(knowledge_fts, 5, '[[', ']]', '...', 32)
```

- `knowledge_fts` — the table
- `5` — the column index (5 = `content`)
- `'[['`, `']]'` — start/end markers
- `'...'` — ellipsis for truncated context
- `32` — max tokens in the snippet

**Output example:**

```
Basic plan: [[$10]]/month. Pro plan: $50/month.
```

The `[[$10]]` shows the matched term.

### 12.7 The BM25 Ranking

FTS5's `bm25()` function computes the BM25 relevance score. Lower is
better (BM25 is a distance metric).

**Why BM25:** It accounts for:
- Term frequency (how often the term appears in the chunk).
- Inverse document frequency (rarer terms are more important).
- Document length (longer chunks are penalized).

**Ordering:** `ORDER BY rank_score ASC`. Best matches first.

### 12.8 The `ChunkResult` DTO

```python
@dataclass(frozen=True, slots=True)
class ChunkResult:
    chunk_id: str
    doc_id: str
    heading: str | None
    snippet: str
    rank_score: float
```

**Note:** `snippet` is a **fragment**, not the full chunk. The caller
can fetch the full chunk via `knowledge_chunks` if needed (rare; usually
the snippet is enough for the AI prompt).

### 12.9 The Score Range

BM25 scores are negative and unbounded. A perfect match (every term in
a short document) might score `-15`. A weak match might score `-2`.

**For provenance:** The score is stored on the `ContextReference.score`
field. It's used for UI display ("this chunk scored 0.87") but not for
filtering (the caller takes the top N by score).

**For UI normalization:** If the UI wants `0.0-1.0`, it can normalize:
`normalized = 1 - (score / min_score)`, where `min_score` is the worst
score in the result set. This is approximate but visually useful.

---

## 13. Retrieval

**File:** `knowledge/retrieval/fts.py`
**Function:** `search_chunks(...)`
**Purpose:** FTS query interface for workflow steps.

### 13.1 The Caller Contract

The workflow step that assembles the AI prompt calls `search_chunks`:

```python
results = await search_chunks(
    session=session,
    project_id=project_id,
    query=customer_message,
    limit=10,
)
```

**The step's responsibilities:**

1. **Choose the query.** Usually the customer's message, but it could be
   a refined query (e.g. "order status" extracted from the message).
2. **Choose the limit.** Usually 10-20 chunks.
3. **Filter results.** E.g. drop chunks with poor scores.
4. **Assemble the prompt.** Concatenate the snippets with headings.
5. **Record provenance.** Create a `ContextReference` for each chunk
   used.

### 13.2 The Session Ownership

`search_chunks` requires an open `AsyncSession`. The caller owns it.
This is because:

- The workflow step may need to do other DB reads (e.g. load case
  history) in the same transaction.
- The FTS search is fast; no benefit to a separate session.

**Consequence:** The workflow step must open a session, perform all
reads, and close the session. No long-lived sessions.

### 13.3 The Project Isolation

Every query filters by `project_id`. The FTS row carries `project_id` as
an unindexed column, and the query filters on it.

**What this prevents:** A workflow step for project A cannot retrieve
chunks from project B, even if the query would match.

**The default:** If `project_id` is not provided, the function raises
`ValidationError`. There is no "search all projects" mode.

### 13.4 The Empty Query

An empty query returns `[]`. The FTS builder produces `""` (no terms),
which matches nothing.

**Why not error:** An empty query is a valid "no results" scenario. The
workflow step can proceed without context.

### 13.5 The Score Threshold

`search_chunks` does NOT filter by score. It returns the top N results
by BM25.

**The caller can filter:**

```python
filtered = [r for r in results if r.rank_score > -10.0]
```

**Why not filter by default:** The optimal threshold depends on the
query and the corpus. The caller (workflow step) knows the context; the
retrieval layer does not.

### 13.6 The No-Embeddings Contract

The current retrieval is **keyword-based (BM25)**. It does not use
embeddings.

**Consequences:**

- **Synonyms don't match.** "Order status" does not match "shipment
  tracking" (different words).
- **Semantic similarity is lost.** "How do I reset my password?" does
  not match "Password recovery instructions" unless the words overlap.

**Mitigations (future):**

- **Query expansion:** The workflow step can generate synonyms (via the
  AI model) and run multiple queries.
- **Hybrid retrieval:** Combine FTS with embeddings. Planned but not
  implemented.

**The current trade-off:** Keyword search is 100x cheaper than
embedding search (no model call, no vector store) and works well for
well-structured knowledge (documentation with consistent terminology).
For vague queries, it underperforms.

---

## 14. The Knowledge Worker

**File:** `workers/knowledge_worker.py`
**Class:** `KnowledgeWorker`
**Purpose:** Periodic sync of every project's index.

### 14.1 The Worker Loop

```python
async def run_once(self, *, now_iso=None):
    project_ids = await self._project_provider()
    for project_id in project_ids:
        try:
            await self._sync_one(project_id, now_iso)
        except Exception as exc:
            logger.exception("knowledge_worker.project_failed", extra={"project_id": project_id})
```

**Per-project try/except:** A failure in one project does not stop the
others. Each project gets its own session and its own commit.

**First pass on start:** The worker does NOT wait `interval_seconds`
before its first pass. It runs immediately, so a freshly-deployed
automation sees its knowledge indexed within seconds.

### 14.2 The Injected Providers

The worker does not know how to enumerate projects. It receives:

- **`project_provider`:** `async () → list[str]` — returns all project
  IDs that have a workspace.
- **`workspace_resolver`:** `(project_id) → Path` — returns the
  filesystem path for a project's workspace.

**The wiring** is in `main.py`:

```python
async def _list_all_projects():
    from omweb.projects import list_projects
    return [p.id for p in await list_projects()]

def _resolve_workspace(project_id: str):
    from omweb.routers.projects import _get_project_workspace_path
    return Path(_get_project_workspace_path(project_id))
```

**Why injected:** The automation service has no dependency on PELDRUN's
project management. The providers are wired at the composition root.

### 14.3 The Interval

`DEFAULT_INTERVAL_SECONDS = 1800` (30 minutes).

**Rationale:**

- Knowledge files change infrequently (daily at most).
- A 30-minute interval catches changes within half an hour.
- The full sync is cheap when nothing changed (hash comparison skips
  everything).

**The operator can override** via `main.py` configuration if needed.

### 14.4 The `run` Loop

```python
async def run(self, stop_event):
    while not stop_event.is_set():
        try:
            await self.run_once()
        except Exception:
            logger.exception("knowledge_worker.loop_error")
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=self._interval_seconds)
```

**The first pass runs immediately** (before the first sleep). This is
different from a pure timer.

### 14.5 The Pass Result

```python
@dataclass(frozen=True, slots=True)
class PassResult:
    projects_seen: int
    projects_synced: int
    projects_failed: int
    total_files_seen: int = 0
    total_ingested: int = 0
    total_skipped: int = 0
    total_deleted: int = 0
    errors: tuple[tuple[str, str], ...] = ()
```

**Aggregated across all projects.** The worker logs one summary per
pass.

**On total failure** (e.g. `project_provider` raises):
`projects_seen=0, errors=(("<provider>", msg),)`.

### 14.6 The Startup Behavior

The `KnowledgeWorker` is registered with the `WorkerSupervisor` in
`main.py`. It starts as soon as the supervisor starts.

**Consequence:** The first sync runs during the automation service's
startup phase. If it takes long (e.g. 100 MB of files), it does not
block other workers (each is an independent asyncio task).

### 14.7 The Shutdown Behavior

The worker's `run` loop checks `stop_event` at the top of each
iteration. On shutdown, the current sync completes (via the 25-second
supervisor timeout), and the worker stops.

**If the sync exceeds 25 seconds:** The supervisor cancels the worker.
The in-flight transaction rolls back; the next startup retries.

### 14.8 The Failure Modes

| Failure | Behavior |
|---|---|
| `project_provider` raises | `PassResult` with `errors`, no projects synced |
| One project's `_sync_one` raises | Logged; other projects continue |
| One file fails to read | Logged in `SyncResult.errors`; other files proceed |
| A file is unreadable (PDF without pypdf) | Indexed with empty text; error logged |
| Sync takes >25s | Cancelled on shutdown; retried on next startup |

---

## 15. Integration with the Context Resolver

**File:** `application/context/resolver.py`
**Purpose:** Assemble context for AI steps.

### 15.1 The Resolver's Knowledge Role

The context resolver's job is to enumerate available knowledge:

- **Not** to retrieve chunks (that's the workflow step's job).
- **Not** to score chunks (FTS does that).
- **Yes** to enumerate files (so the workflow can decide which to
  search).

### 15.2 The `KnowledgeFile` DTO

The resolver returns a tuple of `KnowledgeFile`:

```python
@dataclass(frozen=True, slots=True)
class KnowledgeFile:
    name: str        # File name
    path: str        # Relative path from .peldrun/knowledge/
    size: int        # Bytes
```

**Note:** No content. The resolver does not read files; it lists them.

### 15.3 Why Only File Listing

The workflow step already knows the query (from the customer message).
It does not need the full file list — it needs FTS results.

**Why include file listing at all:**

- **For UI display:** "This automation has access to N knowledge files."
- **For scoping:** "Only search files X and Y."
- **For fallback:** If FTS returns nothing, the step can include entire
  small files.

### 15.4 The Workflow Step's Actual Flow

The workflow step (e.g. `retrieve_knowledge`) does:

1. Call `resolve_context` to get the file list (for context).
2. Extract the customer message from the run input.
3. Call `search_chunks(query=message, project_id=..., limit=10)`.
4. For each result, create a `ContextReference` via `ProvenanceCollector`.
5. Format the results into a prompt block.
6. Return the prompt block + references.

**The resolver provides step 1.** Steps 2-6 are the step's
responsibility.

### 15.5 The Config

The `context_config` fields relevant to knowledge:

```json
{
  "include_knowledge_files": true,
  "knowledge_max_files": 20
}
```

**`include_knowledge_files`:** Whether to enumerate knowledge files at
all. If false, the resolver skips this source.

**`knowledge_max_files`:** Cap the number of files returned. `null` means
all.

**There is no `knowledge_max_chunks` config field.** That's controlled
by the workflow step's `search_chunks(limit=...)` parameter.

### 15.6 The Resolver's Failure Handling

If knowledge enumeration fails (e.g. `list_knowledge_files` raises):

- The resolver logs a WARNING.
- The `knowledge_files` field is empty.
- Other sources continue.

**The AI sees no knowledge context** but still replies. The failure is
isolated.

---

## 16. Provenance and Citations

**File:** `application/context/provenance.py`
**Purpose:** Track which chunks were used in a response.

### 16.1 The Reference Per Chunk

For every chunk used in a prompt, the workflow step creates:

```python
ContextReference(
    source_type=SourceType.PROJECT_KNOWLEDGE,
    source_id=doc_id,
    chunk_id=chunk_id,
    project_id=project_id,
    content_hash=content_hash_text(chunk_content),
    retrieved_at=now_iso,
    score=rank_score,
    extra={
        "file_path": doc_path,
        "heading": chunk_heading,
    },
)
```

**The `extra` dict carries UI-displayable metadata:**

- `file_path` — for opening the source document.
- `heading` — for showing the section name.

### 16.2 The Deduplication

`ProvenanceCollector.add(ref)` deduplicates by
`(source_type, source_id, chunk_id)`. Same chunk used twice (e.g. for
two different paragraphs of the AI reply) = one reference.

**The first occurrence wins.** If the second use has a different score
(e.g. re-ranked), the first score is kept.

### 16.3 The Storage

References are stored in `case_messages.context_references_json`:

```json
{
  "context_references": [
    {
      "source_type": "project_knowledge",
      "source_id": "01a24805-...",
      "chunk_id": "01a24806-...",
      "project_id": "proj-1",
      "content_hash": "sha256:abc...",
      "retrieved_at": "2026-12-06T14:00:00Z",
      "score": -8.5,
      "extra": {
        "file_path": ".peldrun/knowledge/pricing.md",
        "heading": "Basic Plan"
      }
    }
  ]
}
```

### 16.4 The UI Display

When the operator views a draft or outbound message, the UI shows:

- A "Sources" button.
- Clicking it opens a panel listing each reference.
- Each entry shows: file path, heading, snippet (from the chunk).
- Clicking a reference opens the file at the chunk (if the UI supports
  it).

**Consequence:** The operator can verify every claim in the AI's reply.

### 16.5 The Content Hash

`content_hash_text(chunk_content)` computes SHA-256 of the chunk's text
at retrieval time.

**What it verifies:**

- **Integrity:** If someone claims "the source said X", the hash can
  verify that the stored chunk matches.
- **Change detection:** If the source file is later re-ingested with
  different content, the hash will differ. The operator can see "the
  source changed after this reply was generated."

**What it does NOT verify:**

- That the AI cited the source correctly.
- That the AI's claim is actually in the chunk.

**The AI can hallucinate a citation.** The hash only verifies that the
cited chunk existed with the cited text. Whether the AI's reply is
grounded in that chunk is a separate concern (addressed by evaluations).

### 16.6 The Content Hash Coverage

The hash covers only the chunk, not the whole file. A change to a
different chunk does not invalidate this reference.

**Why:** The AI saw only this chunk. The hash should verify what the AI
saw, not the whole document.

**Consequence:** A file edit that only affects other chunks leaves the
reference's hash valid. The reference correctly says "the AI saw this
text at this time, and that text is unchanged."

---

## 17. Failure Modes and Recovery

### 17.1 File Missing During Sync

**Symptom:** File exists in `knowledge_docs` but not on disk.

**Behavior:** The sync deletes the doc, its chunks, and its FTS rows.

**Recovery:** No recovery needed — the deletion is intentional. If the
file should exist, the operator restores it and waits for the next sync.

### 17.2 File Unreadable

**Symptom:** File exists on disk but cannot be read (permissions,
corruption).

**Behavior:** Logged in `SyncResult.errors`. The doc is NOT updated (the
old version, if any, remains).

**Recovery:** The operator fixes the permissions or file. The next sync
reads and updates.

**If no previous version existed:** No doc row is created. The file is
effectively ignored.

### 17.3 Extraction Failure

**Symptom:** File is readable but the extractor returns empty text (e.g.
PDF without pypdf, corrupt DOCX).

**Behavior:** The doc is ingested with `text = ""`. Zero chunks.
`degraded=True, error="<reason>"`.

**Recovery:** The operator installs the missing dependency (e.g.
`pip install pypdf`). The next sync re-ingests with proper extraction.

**The doc exists in the index** — so the operator sees it in the file
list — but has no retrievable content.

### 17.4 Chunking Failure

**Symptom:** Text is extracted but chunking fails (e.g. encoding issue).

**Behavior:** Rare. `chunk_markdown` is defensive and returns empty
list on failure. The doc is recorded with empty chunks.

**Recovery:** Same as 17.3.

### 17.5 FTS Index Corruption

**Symptom:** FTS queries return wrong results or fail.

**Cause:** FTS5 virtual tables are stored alongside regular tables. If
the DB is corrupted or the FTS table is dropped, queries fail.

**Recovery:**

1. `DELETE FROM knowledge_chunks;`
2. `DELETE FROM knowledge_fts;`
3. `DELETE FROM knowledge_docs;`
4. `UPDATE knowledge_sources SET last_synced_at = NULL;`
5. Restart the knowledge worker (or wait for the next pass).

The next sync rebuilds the entire index.

**The data loss:** All chunk-level provenance is lost (the chunks are
new UUIDs). Historical case messages still have their
`context_references_json`, which point to old (now nonexistent) chunk
IDs. **This is acceptable:** the operator can still see "which file was
cited" (via `extra.file_path`), even if the exact chunk is gone.

### 17.6 Sync Stalls (Partial Ingest)

**Symptom:** Sync started but never completed; some files ingested,
some not.

**Behavior:** The transaction rolled back. Nothing was persisted.

**Recovery:** Next sync starts from scratch. Idempotent.

### 17.7 Concurrent Sync

**Symptom:** Two syncs running simultaneously (e.g. two workers).

**Behavior:** SQLite writer lock serializes them. Both eventually
succeed. The second sync sees the first's changes (hash check skips
unchanged files).

**No corruption possible.** The lock + transactions guarantee atomicity.

### 17.8 Large File Overwhelms Memory

**Symptom:** A very large file (e.g. 500 MB PDF) crashes the sync.

**Behavior:** The extractor rejects files >40 MB before loading
(`_MAX_EXTRACT_CHARS * 4`). Files between 40 MB and the actual crash
threshold could still cause problems.

**The threshold is conservative.** Most knowledge files are <10 MB.
Files >40 MB should be split or compressed by the operator.

**Recovery:** Delete or compress the oversized file. The sync proceeds.

### 17.9 Unavailable Embedding Model

**Symptom:** (Future) Hybrid retrieval fails because the embedding
model is unavailable.

**Behavior:** Today, embeddings are not used. This is a future concern.

---

## 18. Extending the Knowledge System

### 18.1 Adding a New File Format

To support `.odt` (OpenDocument Text):

1. **Add detection** in `knowledge/ingest/detect.py`:
   - Extension: `.odt` → new `ExtractorKind.ODT`
   - Magic bytes: `PK\x03\x04` (ODT is ZIP-based)

2. **Add extractor** in `knowledge/ingest/extract.py`:
   - `_extract_odt(data: bytes) -> ExtractResult`
   - Requires `odfpy` or similar library.

3. **Update `extract_text`** to dispatch to the new extractor.

4. **Add tests** in `tests/unit/test_ingest_extract.py`.

5. **Update this document** (Section 7.3).

**No changes to sync, pipeline, chunking, or FTS.** They are
format-agnostic.

### 18.2 Adding a New Chunking Strategy

To add semantic chunking (embeddings-based):

1. **Create** `knowledge/chunking_semantic.py` with
   `chunk_semantic(text, model) -> list[Chunk]`.

2. **Update `ingest_document`** to select chunker based on config.

3. **Ensure `Chunk` DTO is unchanged** (index, heading, content,
   char_count).

4. **Add tests** covering semantic boundaries.

5. **Update this document** (Section 10).

**No changes to FTS, retrieval, or sync.** They consume chunks.

### 18.3 Adding Hybrid Retrieval

To combine FTS + embeddings:

1. **Add `knowledge_embeddings` table** (chunk_id, vector).

2. **Add `knowledge/retrieval/hybrid.py`** with
   `search_hybrid(query, ...)` that combines BM25 and cosine similarity.

3. **Update `search_chunks`** to optionally use hybrid.

4. **Add config** for enabling embeddings per automation.

5. **Add embedding worker** to compute vectors.

6. **Update this document** (Section 13).

**This is a significant feature.** Expect 2-3 engineering sessions.

### 18.4 Adding Recursive Archive Ingestion

To ingest each archive member as its own doc:

1. **Change `sync_project_knowledge`** to handle archives specially:
   - Extract members.
   - For each member, ingest as a separate doc with
     `file_path = "{archive_path}/{member_name}"`.

2. **Cap recursion depth** (e.g. 3 levels).

3. **Update this document** (Section 8.5).

**Consequence:** A ZIP with 50 PDFs becomes 50 docs, each searchable.
Better UX for archive-heavy knowledge.

### 18.5 Adding a New Source

The knowledge system currently uses `.peldrun/knowledge/` as its only
source. To add another (e.g. "shared team knowledge"):

1. **Add a new `source_kind`** in `knowledge_sources`:
   `"team_knowledge"` in addition to `"project_knowledge"`.

2. **Update `sync_project_knowledge`** to sync each source
   independently.

3. **Update `search_chunks`** to optionally filter by `source_kind`.

4. **Update the UI** to distinguish sources.

5. **Update this document.**

### 18.6 The Extension Checklist

Every extension requires:

- [ ] Schema change (if new tables or columns)
- [ ] Migration
- [ ] Detector / extractor / chunker update
- [ ] Retrieval update (if new query behavior)
- [ ] Worker update (if new sync behavior)
- [ ] Unit tests
- [ ] Integration tests
- [ ] Documentation update
- [ ] Config update (if new options)

---

## 19. Troubleshooting

### 19.1 "My knowledge file isn't showing up in AI replies"

**Diagnostic steps:**

1. **Check the file exists on disk:**
   ```powershell
   ls <workspace>\.peldrun\knowledge\
   ```

2. **Check the sync ran:**
   - Look for `knowledge_worker.pass_completed` in logs.
   - Check `knowledge_sources.last_synced_at`.

3. **Check the doc exists in the index:**
   ```sql
   SELECT * FROM knowledge_docs WHERE file_path = 'your_file.md';
   ```

4. **Check chunks exist:**
   ```sql
   SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id = '<doc_id>';
   ```

5. **Check FTS has the chunks:**
   ```sql
   SELECT * FROM knowledge_fts WHERE doc_id = '<doc_id>';
   ```

6. **Run a manual FTS query:**
   ```sql
   SELECT * FROM knowledge_fts WHERE knowledge_fts MATCH '"your" OR "query"';
   ```

**Common causes:**

- **File is empty or whitespace-only** → zero chunks (doc exists but
  nothing to search).
- **File is binary or unreadable** → empty text with `degraded=True`
  (check sync errors).
- **File is >40 MB** → rejected by extractor.
- **Query doesn't match** → BM25 is keyword-based; try different terms.
- **Sync hasn't run yet** → wait 30 minutes, or restart the worker.

### 19.2 "Chunks are too small / too large"

The chunker's `target_chars` (default 1200) controls chunk size.

**To adjust:** Change `DEFAULT_TARGET_CHARS` in
`knowledge/chunking.py`. This affects all future ingests. Existing
chunks are not re-chunked unless the file is edited.

**To re-chunk:** Delete the doc row (and its chunks), wait for the next
sync.

### 19.3 "FTS query returns wrong results"

**Diagnostic:**

1. **Check the query is normalized:** `normalize_arabic` should be
   applied. If calling `search_chunks` directly, this is automatic. If
   building your own FTS query, apply it.

2. **Check the project_id:** The query filters by `project_id`. A query
   with the wrong project ID returns nothing.

3. **Check for special chars:** FTS5 operators (`-`, `*`, `"`) must be
   escaped or the term quoted. The FTS builder does this; direct SQL
   does not.

### 19.4 "Sync hangs or takes too long"

**Possible causes:**

- **Large files:** A 100 MB file hashes slowly. Check `file_size` in
  `knowledge_docs`.
- **Many files:** 10,000 files take ~10 seconds just for hashing.
- **FTS corruption:** If the FTS table is corrupted, queries block.
  Rebuild the index (see 17.5).

**Diagnostic:** Look for `knowledge_worker.pass_completed` in logs.
Compare `files_seen` and `ingested` to expectations.

### 19.5 "Case messages have broken references"

**Symptom:** The UI shows "reference not found" for a case message's
provenance.

**Cause:** The chunk was deleted (file was edited, or index was
rebuilt).

**Behavior:** The reference's `extra.file_path` still points to the
current file. The `chunk_id` is stale.

**Recovery:** The UI should display the file path and heading, not
require the chunk to exist. The reference is a **historical record** of
what the AI saw at generation time — it does not need to match the
current index.

### 19.6 "Arabic text doesn't match"

**Diagnostic:**

1. **Check normalization was applied:** Inspect
   `knowledge_chunks.content` for the doc. It should be normalized
   (no diacritics).

2. **Check the query was normalized:** `search_chunks` handles this
   automatically. Direct FTS queries must apply `normalize_arabic`.

3. **Check for mixed scripts:** Arabic + English in one chunk can
   confuse the tokenizer. Try isolating the Arabic portion.

### 19.7 Debugging SQL Queries

The FTS queries are logged at DEBUG level. To see them:

```python
import logging
logging.getLogger("sqlalchemy.engine").setLevel(logging.DEBUG)
```

**Warning:** This logs the full SQL for every query, including the
content of every chunk. Not safe for production.

**Safer:** Log only the FTS query terms at INFO level by adding a log
line in `search_chunks`.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Engineers debugging retrieval quality, operators
  managing knowledge files, workflow authors
- **Enforcement**: Any change to the ingestion pipeline, chunking
  strategy, FTS schema, or retrieval behavior requires updating this
  document.
- **Review cadence**: Update whenever:
  - A new file format is supported
  - The chunking algorithm changes
  - The FTS tokenizer changes
  - The retrieval API changes
  - A new failure mode is discovered
  - Hybrid retrieval or embeddings land

