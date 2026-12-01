// src/features/memory/components/AISettingsForm.tsx

/**
 * "Automation" tab: the single owner of `MemorySettings.ai`
 * (master switch, extraction, consolidation, cost, batch).
 *
 * Draft / diff / hydration live in `useSettingsDraft`; the save bar in
 * `SettingsSaveBar`. All field layout, help text and model selectors
 * belong to `MemoryAISettingsSection`.
 *
 * Saves go to `PATCH /automation/settings`, which deep-merges nested
 * `extraction` / `consolidation`, so only the changed leaves are sent.
 */

'use client';

import { Loader2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import type {
  MemoryAISettings,
  MemoryAISettingsOverlay,
} from '../types/ai';
import { useMemorySettings } from '../api/queries';
import { usePatchAISettings } from '../api/mutations';
import { useSettingsDraft } from '../lib/useSettingsDraft';
import { MemoryAISettingsSection } from './MemoryAISettingsSection';
import { SettingsSaveBar } from './SettingsSaveBar';

export function AISettingsForm() {
  const { t } = useTranslation('memory');
  const settingsQuery = useMemorySettings();
  const patchAI = usePatchAISettings();

  const serverAi = settingsQuery.data?.ai as MemoryAISettings | undefined;
  const { draft, setDraft, diff, isDirty, reset, markSaved } =
    useSettingsDraft<MemoryAISettings>(serverAi);

  const isSaving = patchAI.isPending;

  async function handleSave() {
    if (!draft || !isDirty || isSaving) return;
    const sent = draft; // edits made while saving must stay dirty
    try {
      await patchAI.mutateAsync(diff as MemoryAISettingsOverlay);
      markSaved(sent);
    } catch {
      // Surfaces through `patchAI.error` in the save bar.
    }
  }

  if (!draft) {
    return (
      <div className="rounded-lg border border-border bg-card p-4">
        <div className="flex items-center gap-2 text-muted-foreground">
          <Loader2 size={14} aria-hidden="true" className="animate-spin" />
          <span className="text-xs">
            {t('settings.ai.loading', 'Loading AI settings...')}
          </span>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <MemoryAISettingsSection value={draft} onChange={setDraft} />
      <SettingsSaveBar
        isDirty={isDirty}
        isSaving={isSaving}
        error={patchAI.error}
        onSave={handleSave}
        onReset={reset}
      />
    </div>
  );
}
