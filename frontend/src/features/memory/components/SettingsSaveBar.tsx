// src/features/memory/components/SettingsSaveBar.tsx

/**
 * The one save bar every settings form uses (error banner + sticky
 * Reset / Save bar). Replaces three copies that differed only in their
 * i18n key prefix.
 *
 * - Targets >= 40px high, text >= 12px: usable on touch and readable in
 *   Arabic script, where 10-11px is hard to read.
 * - The status line is `aria-live="polite"` so a screen reader hears
 *   "No unsaved changes" after a successful save.
 * - Sits above the iOS home indicator via `safe-area-inset-bottom`.
 */

'use client';

import { Loader2, RotateCcw, Save, X as XIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { cn } from '../lib/cn';

export interface SettingsSaveBarProps {
  isDirty: boolean;
  isSaving: boolean;
  /** Shown above the bar while not saving. */
  error?: { message: string } | null;
  onSave: () => void;
  onReset: () => void;
}

const FOCUS_RING =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-1';

export function SettingsSaveBar({
  isDirty,
  isSaving,
  error,
  onSave,
  onReset,
}: SettingsSaveBarProps) {
  const { t } = useTranslation('memory');

  return (
    <>
      {error && !isSaving ? (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-destructive/50 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        >
          <XIcon size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
          <div>
            <strong className="font-semibold">
              {t('settings.saveBar.saveFailed', 'Save failed')}
            </strong>
            <p className="mt-0.5">{error.message}</p>
          </div>
        </div>
      ) : null}

      <div className="sticky bottom-[max(1rem,env(safe-area-inset-bottom))] z-10 flex items-center justify-between gap-2 rounded-md border border-border bg-card/95 px-3 py-2 shadow-lg backdrop-blur">
        <span aria-live="polite" className="text-xs text-muted-foreground">
          {isDirty
            ? t('settings.saveBar.dirtyHint', 'You have unsaved changes')
            : t('settings.saveBar.cleanHint', 'No unsaved changes')}
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onReset}
            disabled={!isDirty || isSaving}
            className={cn(
              'inline-flex min-h-[40px] items-center gap-1.5 rounded-sm border border-border bg-card px-3 text-xs font-medium text-foreground transition-colors',
              'hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50',
              FOCUS_RING,
            )}
          >
            <RotateCcw size={14} aria-hidden="true" />
            {t('settings.saveBar.reset', 'Reset')}
          </button>
          <button
            type="button"
            onClick={onSave}
            disabled={!isDirty || isSaving}
            className={cn(
              'inline-flex min-h-[40px] items-center gap-1.5 rounded-sm bg-primary px-3 text-xs font-medium text-primary-foreground transition-colors',
              'hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50',
              FOCUS_RING,
            )}
          >
            {isSaving ? (
              <>
                <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                {t('settings.saveBar.saving', 'Saving...')}
              </>
            ) : (
              <>
                <Save size={14} aria-hidden="true" />
                {t('settings.saveBar.save', 'Save changes')}
              </>
            )}
          </button>
        </div>
      </div>
    </>
  );
}
