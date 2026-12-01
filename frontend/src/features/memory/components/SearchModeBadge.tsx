// src/features/memory/components/SearchModeBadge.tsx

/**
 * A small chip that reports WHICH retrieval strategy produced
 * a given `/api/memory/search` result set.
 *
 * Values come directly from `SearchMemoryResponse.search_mode`:
 *
 *   * `"fts"`    -> "Keyword"  (gray)
 *   * `"vector"` -> "Semantic" (blue)
 *   * `"hybrid"` -> "Hybrid"   (green)
 *
 * Compound modes
 * --------------
 *
 * The backend does NOT restrict `search_mode` to the three
 * canonical values above. The retrieval pipeline can report a
 * COMPOUND mode joined by `+`, where the first segment is the
 * base retrieval strategy and the remaining segments are
 * enhancement stages layered on top. Real examples observed in
 * production:
 *
 *     "hybrid+graph+rerank"
 *     "vector+rerank"
 *     "fts+expand"
 *     "hybrid+hyde+graph"
 *
 * The badge therefore PARSES compound modes:
 *
 *   1. Split on `+`.
 *   2. The first segment that resolves to a canonical mode
 *      becomes the base badge ("Hybrid" for the example
 *      above).
 *   3. Every remaining segment is an "enhancement" and is
 *      surfaced in the tooltip and as a compact `+N` marker
 *      inside the badge, so the operator knows the pipeline
 *      did more than the label alone suggests.
 *
 * If NO segment resolves to a known mode (a genuine protocol
 * drift, e.g. the backend invents a new base vocabulary), the
 * badge renders nothing and logs a development-only warning
 * with the exact unexpected value -- silence is better than
 * fabricating a label that could mislead the operator about
 * which retrieval actually ran.
 *
 * Purpose
 * -------
 *
 * A single visual indicator that the operator is looking at
 * semantic recall rather than pure lexical search. Two real
 * use cases drove its creation:
 *
 *   1. **Configuration verification.** After enabling embeddings
 *      in Settings -> Memory, the user needs to SEE that the
 *      search now uses vector cosine (or hybrid) rather than
 *      silently falling back to FTS because the pipeline
 *      failed to initialize. A "Keyword" badge after enabling
 *      embeddings is an immediate, actionable signal.
 *
 *   2. **Debugging "why is this query empty?".** When FTS
 *      returns nothing and vector was supposed to cover the
 *      semantic gap, seeing `"fts"` on the empty-result panel
 *      tells the operator "the vector path did not
 *      participate" -- which narrows the investigation to
 *      embedding configuration rather than "the memory DB has
 *      no relevant entries".
 *
 * Layout contract
 * ---------------
 *
 * Compact: fits on the same line as the panel header, with
 * height matched to the existing icon+label chip (see the
 * "Similar memories" header). No wrapping on narrow layouts;
 * the label collapses to icon-only below the `sm:` breakpoint
 * so the panel keeps its single-line header at narrow widths.
 * The `+N` enhancement marker is intentionally kept visible
 * at all breakpoints: it is tiny (three glyphs) and its whole
 * value is being glanceable.
 *
 * Accessibility
 * -------------
 *
 * `title` carries a longer human-readable description of what
 * the mode MEANS (not just its label), including the full
 * pipeline stages for compound modes, so a sighted user who
 * hovers learns the difference without reading the docs. The
 * `aria-label` includes the mode word and, when present, the
 * enhancement count so a screen reader announces
 * "Hybrid search mode with 2 enhancements" instead of just
 * reading "chip".
 */

'use client';

import { Layers, Search, Sparkles } from 'lucide-react';

import { cn } from '../lib/cn';

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface SearchModeBadgeProps {
  /**
   * The strategy reported by the search endpoint.
   *
   * Typed as the canonical union PLUS `(string & {})` so
   * TypeScript still autocompletes the known modes while
   * accepting any other string the backend may emit -- most
   * importantly the compound `"base+enhancement1+..."` form.
   *
   * `undefined` means "the response did not carry the field"
   * (older backend, partial rollout) and also renders nothing.
   */
  mode: 'fts' | 'vector' | 'hybrid' | (string & {}) | undefined;

  /** Extra classes on the wrapping `<span>`. */
  className?: string;
}

// ---------------------------------------------------------------------------
// Canonical mode metadata
// ---------------------------------------------------------------------------

/**
 * Visual + textual configuration per canonical base mode.
 *
 * Colors follow the app's existing chip palette:
 *   - gray   = neutral / fallback (FTS is the safe default)
 *   - blue   = informational / semantic (matches the
 *              embedding-related accents in the settings page)
 *   - green  = "both signals agree" (hybrid is the best case)
 *
 * `title` text is deliberately explanatory, not just a label.
 * The user hover target is small (a chip), so the tooltip is
 * where the actual meaning lives.
 */
const MODE_CONFIG = {
  fts: {
    label: 'Keyword',
    title:
      'Keyword search: exact word matches (BM25). Semantic recall did not contribute to these results.',
    Icon: Search,
    classes:
      'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
  },
  vector: {
    label: 'Semantic',
    title:
      'Semantic search: meaning-based matching via embeddings. No keyword matches were found, but entries with similar meaning were.',
    Icon: Sparkles,
    classes:
      'bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300',
  },
  hybrid: {
    label: 'Hybrid',
    title:
      'Hybrid search: keyword matches AND semantic similarity, combined via Reciprocal Rank Fusion. The highest-quality mode.',
    Icon: Layers,
    classes:
      'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300',
  },
} as const;

type ModeKey = keyof typeof MODE_CONFIG;

// ---------------------------------------------------------------------------
// Alias resolution
// ---------------------------------------------------------------------------

/**
 * Synonym map from common backend variants to canonical
 * `MODE_CONFIG` keys.
 *
 * The backend's `service.last_search_mode` is an
 * implementation detail of the retrieval provider, and
 * different deployments/providers have historically emitted
 * different spellings for the same base strategy. The
 * frontend is not the source of truth here -- the backend is
 * -- so we accept a generous set of aliases rather than force
 * every provider to speak the exact same vocabulary.
 *
 * Keys are pre-normalized (lowercase, no whitespace) because
 * `resolveSegment` normalizes the input BEFORE consulting
 * this map.
 */
const MODE_ALIASES: Readonly<Record<string, ModeKey>> = {
  // Semantic / vector variants.
  semantic: 'vector',
  vector_search: 'vector',
  embedding: 'vector',
  embeddings: 'vector',
  dense: 'vector',

  // Keyword / lexical variants.
  keyword: 'fts',
  fulltext: 'fts',
  full_text: 'fts',
  lexical: 'fts',
  bm25: 'fts',
  sparse: 'fts',

  // Hybrid / fusion variants.
  rrf: 'hybrid',
  hybrid_search: 'hybrid',
  combined: 'hybrid',
  fusion: 'hybrid',
};

// ---------------------------------------------------------------------------
// Enhancement labels
// ---------------------------------------------------------------------------

/**
 * Human-readable labels for enhancement segments that appear
 * after the base mode in a compound `search_mode` string.
 *
 * These are display-only: an enhancement segment that is NOT
 * in this map still counts (it shows in the `+N` marker and
 * the raw token is included in the tooltip), we just cannot
 * upgrade it to a friendlier phrase. This keeps the badge
 * forward-compatible when the backend adds a new pipeline
 * stage -- the operator sees `+1` and the raw token in the
 * tooltip, and can add a friendly label here later.
 */
const ENHANCEMENT_LABELS: Readonly<Record<string, string>> = {
  graph: 'graph expansion',
  rerank: 'cross-encoder rerank',
  expand: 'query expansion',
  decompose: 'query decomposition',
  hyde: 'HyDE (hypothetical document embeddings)',
};

// ---------------------------------------------------------------------------
// Compound mode parsing
// ---------------------------------------------------------------------------

/**
 * A single resolution of a (possibly compound) `search_mode`
 * value.
 *
 *   * `base`         -- the canonical key for the badge label.
 *   * `enhancements` -- the remaining pipeline stages, raw
 *                       tokens as emitted by the backend
 *                       (lowercase).
 *   * `raw`          -- the full input after trim + lowercase,
 *                       used verbatim in the tooltip so the
 *                       operator can correlate the chip with
 *                       the network response without guessing.
 */
interface ResolvedMode {
  base: ModeKey;
  enhancements: string[];
  raw: string;
}

/**
 * Resolve one lowercase, whitespace-trimmed segment to a
 * canonical `ModeKey`, or `undefined` if it is not a base
 * mode. Canonical keys are checked first so a future alias
 * cannot shadow a real mode.
 */
function resolveSegment(segment: string): ModeKey | undefined {
  if (segment in MODE_CONFIG) {
    return segment as ModeKey;
  }
  return MODE_ALIASES[segment];
}

/**
 * Parse a raw `search_mode` value (canonical or compound) into
 * a `ResolvedMode`, or `undefined` if no segment resolves to a
 * base mode.
 *
 * The first `+`-separated segment that maps to a base mode
 * becomes `base`. This tolerates pipelines that list an
 * enhancement BEFORE the base (e.g. `"graph+hybrid"`), which
 * a strict "first token must be base" contract would reject.
 * Segments that do not resolve to a base mode are collected
 * as enhancements, preserving order.
 */
function resolveMode(mode: unknown): ResolvedMode | undefined {
  if (typeof mode !== 'string') {
    return undefined;
  }

  const raw = mode.trim().toLowerCase();
  if (!raw) {
    return undefined;
  }

  const segments = raw
    .split('+')
    .map((part) => part.trim())
    .filter(Boolean);
  if (segments.length === 0) {
    return undefined;
  }

  let base: ModeKey | undefined;
  const enhancements: string[] = [];

  for (const segment of segments) {
    const candidate = resolveSegment(segment);
    if (candidate !== undefined && base === undefined) {
      base = candidate;
    } else {
      // Either the segment is not a base mode, or we already
      // found the base and this is an additional token -- in
      // both cases it is an enhancement from the badge's point
      // of view. (Duplicate base tokens are not expected, but
      // if they occur they appear as enhancements rather than
      // silently overriding the base.)
      enhancements.push(segment);
    }
  }

  if (base === undefined) {
    return undefined;
  }

  return { base, enhancements, raw };
}

/**
 * Build the tooltip for a resolved mode.
 *
 * Canonical modes with no enhancements fall through to the
 * static `MODE_CONFIG[base].title` -- no pipeline suffix is
 * appended, keeping the common case identical to before this
 * change. Compound modes get a `Pipeline stages:` suffix that
 * names each enhancement with its friendly label when one is
 * known, and the raw token otherwise.
 */
function buildTitle(resolved: ResolvedMode): string {
  const baseTitle = MODE_CONFIG[resolved.base].title;
  if (resolved.enhancements.length === 0) {
    return baseTitle;
  }

  const stageLabels = resolved.enhancements.map(
    (token) => ENHANCEMENT_LABELS[token] ?? token,
  );

  return `${baseTitle} Pipeline stages: ${stageLabels.join(' + ')}.`;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function SearchModeBadge({
  mode,
  className,
}: SearchModeBadgeProps) {
  const resolved = resolveMode(mode);

  // Absent / unparseable -> render nothing. See the docstring
  // on `mode` for why silence is preferable to a fabricated
  // badge: a badge that says "Hybrid" on a deployment that is
  // FTS-only is actively misleading.
  if (!resolved) {
    if (
      process.env.NODE_ENV === 'development' &&
      mode !== undefined &&
      mode !== null &&
      mode !== ''
    ) {
      // Diagnostic only. The warning names the exact unexpected
      // value AND the full list of accepted canonical keys, so
      // the operator can compare it with the backend response
      // in the Network tab without reading this file. The
      // compound-mode format is spelled out so a future reader
      // does not mistake a legitimate pipeline string for a
      // protocol bug.
      // eslint-disable-next-line no-console
      console.warn(
        `[SearchModeBadge] Unrecognized search_mode ` +
          `${JSON.stringify(mode)}. Expected one of ` +
          `${Object.keys(MODE_CONFIG).join(', ')}, ` +
          `any known alias (e.g. "semantic", "keyword", "rrf"), ` +
          `or a compound "base+enhancement1+..." string whose ` +
          `segments include at least one canonical base mode.`,
      );
    }
    return null;
  }

  const config = MODE_CONFIG[resolved.base];
  const title = buildTitle(resolved);
  const hasEnhancements = resolved.enhancements.length > 0;

  const ariaLabel = hasEnhancements
    ? `${config.label} search mode with ${resolved.enhancements.length} enhancements`
    : `${config.label} search mode`;

  return (
    <span
      title={title}
      aria-label={ariaLabel}
      className={cn(
        'inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium',
        config.classes,
        className,
      )}
    >
      <config.Icon size={9} aria-hidden="true" />
      <span className="hidden sm:inline">{config.label}</span>
      {hasEnhancements && (
        // Compact enhancement marker. Kept outside the
        // `hidden sm:inline` label so mobile still learns that
        // the pipeline did more than the base label implies.
        // Rendered with `aria-hidden` because the aria-label
        // on the parent already announces the enhancement
        // count; a screen reader that read both would double
        // the number.
        <span
          aria-hidden="true"
          className="text-[8px] font-bold opacity-70"
        >
          +{resolved.enhancements.length}
        </span>
      )}
    </span>
  );
}
