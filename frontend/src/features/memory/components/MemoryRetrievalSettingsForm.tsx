// src/features/memory/components/MemoryRetrievalSettingsForm.tsx

/**
 * Retrieval strategy settings form ("Search" tab).
 *
 * Owns these `MemoryRetrievalSettings` fields:
 *
 *   * Strategy:   mode (lexical / vector / hybrid / automatic)
 *   * Tuning:     vector_alpha, rrf_k, min_lexical_score,
 *                 min_vector_similarity
 *   * Rerank:     rerank_enabled, rerank_max_candidates,
 *                 rerank_timeout_seconds, rerank_batch_size
 *
 * NOT owned here (so no field is edited in two places):
 *   * agentic_* and graph_search_*  -> `AgenticSettingsForm`
 *   * always_retrieve, retrieval_v2, min_coverage have no UI yet.
 *
 * Draft / diff / hydration come from `useSettingsDraft`; the save bar
 * from `SettingsSaveBar`. Only changed leaves are PATCHed.
 */

'use client';

import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, Sparkles, Zap } from 'lucide-react';

import type { MemoryRetrievalSettings } from '../types/embedding';
import { DEFAULT_MEMORY_RETRIEVAL_SETTINGS } from '../types/embedding';

import { useMemorySettings } from '../api/queries';
import { usePatchSettings } from '../api/mutations';
import { MemorySection } from './MemorySection';
import { MemoryField, MEMORY_FIELD_INPUT_CLASS } from './MemoryField';
import { MemoryBanner } from './MemoryBanner';
import { SettingsSaveBar } from './SettingsSaveBar';
import { useSettingsDraft } from '../lib/useSettingsDraft';
import { cn } from '../lib/cn';

// ---------------------------------------------------------------------------
// Bounds -- mirror backend Pydantic validators exactly
// ---------------------------------------------------------------------------

const BOUNDS = {
  vector_alpha: { min: 0.0, max: 1.0, step: 0.05 },
  min_lexical_score: { min: 0.0, max: 1.0, step: 0.05 },
  min_vector_similarity: { min: 0.0, max: 1.0, step: 0.05 },
  rrf_k: { min: 1, max: 100, step: 1 },
  rerank_max_candidates: { min: 1, max: 100, step: 1 },
  rerank_timeout_seconds: { min: 1.0, max: 30.0, step: 0.5 },
  rerank_batch_size: { min: 1, max: 20, step: 1 },
} as const;

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function MemoryRetrievalSettingsForm() {
  const { t } = useTranslation('memory');
  const settingsQuery = useMemorySettings();
  const patchSettings = usePatchSettings();

  // Frontend defaults are merged INTO the server snapshot, so draft and
  // baseline share one shape (otherwise a backend that omits a newer
  // field would show it as a phantom edit, and Reset would drop it).
  const rawRetrieval = settingsQuery.data?.retrieval as
    | MemoryRetrievalSettings
    | undefined;
  const serverRetrieval = useMemo<MemoryRetrievalSettings | undefined>(
    () =>
      rawRetrieval
        ? { ...DEFAULT_MEMORY_RETRIEVAL_SETTINGS, ...rawRetrieval }
        : undefined,
    [rawRetrieval],
  );

  const { draft, baseline, setDraft, reset, markSaved } =
    useSettingsDraft<MemoryRetrievalSettings>(serverRetrieval);

  const isSaving = patchSettings.isPending;

  // Only the keys this form owns are ever sent: the agentic and graph
  // keys belong to `AgenticSettingsForm`, and two forms patching the
  // same key would be last-write-wins.
  const diff = useMemo<Partial<MemoryRetrievalSettings>>(() => {
    if (!draft || !baseline) return {};
    const out: Record<string, unknown> = {};
    for (const key of OWNED_KEYS) {
      if (draft[key] !== baseline[key]) out[key] = draft[key];
    }
    return out as Partial<MemoryRetrievalSettings>;
  }, [draft, baseline]);
  const hasChanges = Object.keys(diff).length > 0;

  // ---- Actions ------------------------------------------------
  async function handleSave() {
    if (!draft || !hasChanges || isSaving) return;
    const sent = draft; // edits made while saving must stay dirty
    try {
      await patchSettings.mutateAsync({
        retrieval: diff,
      } as Parameters<typeof patchSettings.mutate>[0]);
      markSaved(sent);
    } catch {
      // Surfaces through `patchSettings.error` in the save bar.
    }
  }

  function update<K extends keyof MemoryRetrievalSettings>(
    key: K,
    value: MemoryRetrievalSettings[K],
  ) {
    setDraft((prev) => ({ ...prev, [key]: value }));
  }

  // ---- Loading state ------------------------------------------
  if (!draft) {
    return (
      <div className="rounded-lg border border-border bg-card p-4">
        <div className="flex items-center gap-2 text-muted-foreground">
          <Loader2 size={14} aria-hidden="true" className="animate-spin" />
          <span className="text-xs">
            {t('settings.retrieval.loading', 'Loading retrieval settings...')}
          </span>
        </div>
      </div>
    );
  }

  // hybrid/automatic fuse two result lists (alpha, rrf_k, lexical
  // threshold); vector mode still applies the vector threshold.
  const usesFusion = draft.mode === 'hybrid' || draft.mode === 'automatic';
  const showTuning = draft.mode !== 'lexical';

  // ---- Render -------------------------------------------------
  return (
    <div className="space-y-4">
      <MemorySection
        icon={Sparkles}
        title={t('settings.retrieval.title', 'Retrieval Strategy')}
        subtitle={t(
          'settings.retrieval.subtitle',
          'How the memory subsystem searches: lexical, semantic, or fused',
        )}
        accent="cyan"
      >
        <div className="space-y-4">
          {/* ---------- Strategy ---------- */}
          <MemoryField
            label={t('settings.retrieval.mode', 'Search mode')}
            help={t(
              'settings.retrieval.modeHelp',
              'lexical = FTS only; vector = embeddings only; hybrid = both + RRF; automatic = short queries use lexical, long use hybrid.',
            )}
          >
            <select
              value={draft.mode}
              onChange={(e) =>
                update(
                  'mode',
                  e.target.value as MemoryRetrievalSettings['mode'],
                )
              }
              className={MEMORY_FIELD_INPUT_CLASS}
            >
              <option value="lexical">
                {t('settings.retrieval.modeOptions.lexical', 'Lexical (BM25 only)')}
              </option>
              <option value="vector">
                {t('settings.retrieval.modeOptions.vector', 'Vector (cosine similarity only)')}
              </option>
              <option value="hybrid">
                {t('settings.retrieval.modeOptions.hybrid', 'Hybrid (FTS + Vector, fused via RRF)')}
              </option>
              <option value="automatic">
                {t('settings.retrieval.modeOptions.automatic', 'Automatic (adaptive by query length)')}
              </option>
            </select>
          </MemoryField>

          {draft.mode === 'lexical' && (
            <MemoryBanner
              tone="info"
              message={t(
                'settings.retrieval.lexicalHint',
                'Lexical mode does not use embeddings or reranking. Switch to hybrid or vector to enable semantic recall.',
              )}
            />
          )}

          {/* ---------- Fusion tuning ---------- */}
          {showTuning && (
            <div className="rounded-md border border-border/60 p-3 space-y-3">
              <h4 className="text-[11px] font-semibold uppercase tracking-wider text-foreground">
                {usesFusion
                  ? t('settings.retrieval.fusionTitle', 'Fusion Tuning')
                  : t('settings.retrieval.vectorTuningTitle', 'Vector tuning')}
              </h4>

{usesFusion && (
              <MemoryField
                label={t('settings.retrieval.vectorAlpha', 'Vector weight (α)')}
                help={t(
                  'settings.retrieval.vectorAlphaHelp',
                  '0.0 = pure lexical, 1.0 = pure vector. 0.5 = balanced. Only consulted when mode is hybrid or automatic.',
                )}
              >
                <div className="flex items-center gap-2">
                  <input
                    type="range"
                    value={draft.vector_alpha}
                    min={BOUNDS.vector_alpha.min}
                    max={BOUNDS.vector_alpha.max}
                    step={BOUNDS.vector_alpha.step}
                    onChange={(e) =>
                      update('vector_alpha', Number(e.target.value))
                    }
                    className="flex-1 accent-primary"
                  />
                  <span className="text-[11px] font-mono tabular-nums min-w-[3rem] text-end">
                    {draft.vector_alpha.toFixed(2)}
                  </span>
                </div>
              </MemoryField>
)}

              <div className="grid grid-cols-2 gap-2">
{usesFusion && (
                <MemoryField
                  label={t('settings.retrieval.rrfK', 'RRF k')}
                  help={t(
                    'settings.retrieval.rrfKHelp',
                    'Smoothing constant for rank fusion (60 is standard). Used only when the vector weight is exactly 0.5; any other weight uses weighted fusion.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.rrf_k}
                    min={BOUNDS.rrf_k.min}
                    max={BOUNDS.rrf_k.max}
                    step={BOUNDS.rrf_k.step}
                    onChange={(e) =>
                      update('rrf_k', Number(e.target.value))
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
)}
{usesFusion && (
                <MemoryField
                  label={t(
                    'settings.retrieval.minLexical',
                    'Min lexical score',
                  )}
                  help={t(
                    'settings.retrieval.minLexicalHelp',
                    'Below this normalized BM25 threshold, hits are dropped before fusion.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.min_lexical_score}
                    min={BOUNDS.min_lexical_score.min}
                    max={BOUNDS.min_lexical_score.max}
                    step={BOUNDS.min_lexical_score.step}
                    onChange={(e) =>
                      update('min_lexical_score', Number(e.target.value))
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
)}
                <MemoryField
                  label={t(
                    'settings.retrieval.minVector',
                    'Min vector similarity',
                  )}
                  help={t(
                    'settings.retrieval.minVectorHelp',
                    'Below this cosine similarity, hits are dropped before fusion.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.min_vector_similarity}
                    min={BOUNDS.min_vector_similarity.min}
                    max={BOUNDS.min_vector_similarity.max}
                    step={BOUNDS.min_vector_similarity.step}
                    onChange={(e) =>
                      update(
                        'min_vector_similarity',
                        Number(e.target.value),
                      )
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
              </div>
            </div>
          )}

          {/* ---------- Reranking (Phase 5A) ---------- */}
          <div
            className={cn(
              'rounded-md border p-3 space-y-3',
              draft.rerank_enabled
                ? 'border-emerald-300/40 dark:border-emerald-700/30'
                : 'border-border/60',
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Zap
                  size={12}
                  className={cn(
                    draft.rerank_enabled
                      ? 'text-emerald-600 dark:text-emerald-400'
                      : 'text-muted-foreground',
                  )}
                />
                <h4 className="text-[11px] font-semibold uppercase tracking-wider text-foreground">
                  {t(
                    'settings.retrieval.rerankTitle',
                    'LLM Reranking',
                  )}
                </h4>
              </div>
            </div>

            <label
              className={cn(
                'inline-flex items-center gap-2 text-xs cursor-pointer',
              )}
            >
              <input
                type="checkbox"
                checked={draft.rerank_enabled}
                onChange={(e) =>
                  update('rerank_enabled', e.target.checked)
                }
                // Lexical mode cannot START reranking, but an already-on
                // flag must stay switchable off.
                disabled={draft.mode === 'lexical' && !draft.rerank_enabled}
                className="h-3.5 w-3.5 rounded border-border text-primary focus:ring-2 focus:ring-primary focus:ring-offset-0 cursor-pointer"
              />
              <span className="font-medium text-foreground">
                {t(
                  'settings.retrieval.rerankEnabled',
                  'Enable LLM reranking',
                )}
              </span>
            </label>

            <p className="text-[10px] leading-snug text-muted-foreground">
              {t(
                'settings.retrieval.rerankHelp',
                'When on, the fused top-K candidates are re-scored by the extraction model for query relevance. Requires a model in Automation settings. Any failure (timeout, unreachable) silently falls back to RRF ordering.',
              )}
            </p>

            {draft.mode === 'lexical' && draft.rerank_enabled && (
              <MemoryBanner
                tone="warning"
                message={t(
                  'settings.retrieval.rerankLexicalConflict',
                  'Reranking only runs in hybrid or vector modes. Switch mode above to activate.',
                )}
              />
            )}

            {draft.rerank_enabled && draft.mode !== 'lexical' && (
              <div className="grid grid-cols-3 gap-2">
                <MemoryField
                  label={t(
                    'settings.retrieval.rerankMaxCandidates',
                    'Max candidates',
                  )}
                  help={t(
                    'settings.retrieval.rerankMaxCandidatesHelp',
                    'Top-K sent to the LLM. Remaining candidates keep RRF order.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.rerank_max_candidates}
                    min={BOUNDS.rerank_max_candidates.min}
                    max={BOUNDS.rerank_max_candidates.max}
                    step={BOUNDS.rerank_max_candidates.step}
                    onChange={(e) =>
                      update(
                        'rerank_max_candidates',
                        Number(e.target.value),
                      )
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
                <MemoryField
                  label={t(
                    'settings.retrieval.rerankTimeout',
                    'Timeout (s)',
                  )}
                  help={t(
                    'settings.retrieval.rerankTimeoutHelp',
                    'Per-batch. 3s is healthy latency + headroom. Do not exceed 10s.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.rerank_timeout_seconds}
                    min={BOUNDS.rerank_timeout_seconds.min}
                    max={BOUNDS.rerank_timeout_seconds.max}
                    step={BOUNDS.rerank_timeout_seconds.step}
                    onChange={(e) =>
                      update(
                        'rerank_timeout_seconds',
                        Number(e.target.value),
                      )
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
                <MemoryField
                  label={t(
                    'settings.retrieval.rerankBatchSize',
                    'Batch size',
                  )}
                  help={t(
                    'settings.retrieval.rerankBatchSizeHelp',
                    'Candidates per LLM call. Set = max_candidates for single-call.',
                  )}
                >
                  <input
                    type="number"
                    value={draft.rerank_batch_size}
                    min={BOUNDS.rerank_batch_size.min}
                    max={BOUNDS.rerank_batch_size.max}
                    step={BOUNDS.rerank_batch_size.step}
                    onChange={(e) =>
                      update(
                        'rerank_batch_size',
                        Number(e.target.value),
                      )
                    }
                    className={MEMORY_FIELD_INPUT_CLASS}
                  />
                </MemoryField>
              </div>
            )}
          </div>
        </div>
      </MemorySection>

      <SettingsSaveBar
        isDirty={hasChanges}
        isSaving={isSaving}
        error={patchSettings.error}
        onSave={handleSave}
        onReset={reset}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Ownership
// ---------------------------------------------------------------------------

/** The `MemoryRetrievalSettings` keys this form is the single owner of. */
const OWNED_KEYS = [
  'mode',
  'vector_alpha',
  'min_lexical_score',
  'min_vector_similarity',
  'rrf_k',
  'rerank_enabled',
  'rerank_max_candidates',
  'rerank_timeout_seconds',
  'rerank_batch_size',
] as const satisfies readonly (keyof MemoryRetrievalSettings)[];
