// src/app/memory/settings/page.tsx

/**
 * Memory settings page (`/memory/settings`).
 *
 * Reachable even when `mode === 'disabled'` -- this page is the only path
 * back to a working memory subsystem.
 *
 * Structure
 *   StatusStrip  what is actually running, and why something is not
 *   Tabs         General | Search | Automation | Graph & agentic | Projects
 *   Panels       one form per backend object (no setting edited in two places)
 *
 * Tab order follows dependencies: Automation holds the `ai.enabled` master
 * switch and the models that Graph & agentic relies on, so it comes first.
 *
 * The active tab lives in the URL (`?tab=search`) so refresh, back/forward and
 * deep links (from Diagnostics, from a status chip) all work.
 *
 * Requires Tailwind >= 3.3 for logical utilities (`border-s-2`).
 */
'use client';

import {
  Suspense,
  useCallback,
  useRef,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { useTranslation } from 'react-i18next';
import {
  ArrowRight,
  Brain,
  BrainCircuit,
  FolderCog,
  ListChecks,
  Search as SearchIcon,
  Settings as SettingsIcon,
} from 'lucide-react';

import { useMemorySettings } from '../../../features/memory/api/queries';
import { SettingsForm } from '../../../features/memory/components/SettingsForm';
import { AISettingsForm } from '../../../features/memory/components/AISettingsForm';
import { MemoryRetrievalSettingsForm } from '../../../features/memory/components/MemoryRetrievalSettingsForm';
import { AgenticSettingsForm } from '../../../features/memory/components/AgenticSettingsForm';
import { MemorySection } from '../../../features/memory/components/MemorySection';
import { cn } from '../../../features/memory/lib/cn';

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

const TABS = [
  { id: 'general', labelKey: 'settings.sidebar.general', defaultLabel: 'General', icon: SettingsIcon },
  // Was "Semantic Search". The tab also holds the lexical strategy, so
  // "Search" is the accurate name; the embedding card keeps "Embedding model".
  { id: 'search', labelKey: 'settings.sidebar.search', defaultLabel: 'Search', icon: SearchIcon },
  { id: 'automation', labelKey: 'settings.sidebar.automation', defaultLabel: 'Automation', icon: ListChecks },
  { id: 'agentic', labelKey: 'settings.sidebar.agentic', defaultLabel: 'Graph & agentic', icon: BrainCircuit },
  { id: 'projects', labelKey: 'settings.sidebar.projects', defaultLabel: 'Projects', icon: FolderCog },
] as const;

type TabId = (typeof TABS)[number]['id'];

function isTabId(value: string | null): value is TabId {
  return TABS.some((tab) => tab.id === value);
}

const FOCUS_RING =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-1';

// ---------------------------------------------------------------------------
// Settings shape used by the status strip
// ---------------------------------------------------------------------------
// Replace with the real MemorySettings type once it exposes these fields.

interface LooseSettings {
  mode?: string; // 'disabled' | 'read_only' | 'read_write'
  retrieval?: {
    mode?: string; // 'lexical' | 'vector' | 'hybrid' | 'automatic'
    agentic_enabled?: boolean;
    graph_search_enabled?: boolean;
  };
  embedding?: { enabled?: boolean; model_key?: string | null };
  ai?: {
    enabled?: boolean;
    extraction_enabled?: boolean;
    graph_indexing_enabled?: boolean;
  };
  project_overrides?: Record<string, object>;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function MemorySettingsPage() {
  // useSearchParams needs a Suspense boundary in the app router.
  return (
    <Suspense fallback={null}>
      <MemorySettingsContent />
    </Suspense>
  );
}

function MemorySettingsContent() {
  const { t } = useTranslation('memory');
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const settingsQuery = useMemorySettings();
  const settings = settingsQuery.data as unknown as LooseSettings | undefined;

  const requested = searchParams.get('tab');
  const activeTab: TabId = isTabId(requested) ? requested : 'general';
  const tabRefs = useRef<Partial<Record<TabId, HTMLButtonElement | null>>>({});

  const selectTab = useCallback(
    (id: TabId) => {
      const params = new URLSearchParams(searchParams.toString());
      params.set('tab', id);
      router.replace(`${pathname}?${params.toString()}`, { scroll: false });
    },
    [pathname, router, searchParams],
  );

  // WAI-ARIA tabs: arrows move focus + selection, Home/End jump. Horizontal
  // arrows are mirrored in RTL.
  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const rtl = document.documentElement.dir === 'rtl';
    let next = index;
    switch (event.key) {
      case 'ArrowDown': next = index + 1; break;
      case 'ArrowUp': next = index - 1; break;
      case 'ArrowRight': next = index + (rtl ? -1 : 1); break;
      case 'ArrowLeft': next = index + (rtl ? 1 : -1); break;
      case 'Home': next = 0; break;
      case 'End': next = TABS.length - 1; break;
      default: return;
    }
    event.preventDefault();
    const target = TABS[(next + TABS.length) % TABS.length];
    selectTab(target.id);
    tabRefs.current[target.id]?.focus();
  };

  const embeddingSummary = settings?.embedding
    ? settings.embedding.enabled
      ? t('settings.embedding.state.enabledWithModel', {
          model: settings.embedding.model_key ?? t('settings.embedding.state.noModel'),
        })
      : t('settings.embedding.state.disabled')
    : t('settings.embedding.linkDescription');

  const overrideEntries = Object.entries(settings?.project_overrides ?? {});

  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:gap-6">
      {/* ============ Tabs (horizontal scroller on mobile, sidebar on lg) ============ */}
      <aside className="lg:w-60 lg:shrink-0">
        <div className="lg:sticky lg:top-4">
          <div className="mb-3">
            <h2 className="font-heading text-lg font-semibold text-foreground">
              {t('settings.title')}
            </h2>
            <p className="text-xs text-muted-foreground">{t('settings.description')}</p>
          </div>

          <div
            role="tablist"
            aria-label={t('settings.title')}
            className="-mx-1 flex gap-1 overflow-x-auto px-1 pb-1 lg:mx-0 lg:flex-col lg:overflow-visible lg:px-0 lg:pb-0"
          >
            {TABS.map((tab, index) => {
              const Icon = tab.icon;
              const isActive = tab.id === activeTab;
              return (
                <button
                  key={tab.id}
                  ref={(el) => {
                    tabRefs.current[tab.id] = el;
                  }}
                  type="button"
                  role="tab"
                  id={`tab-${tab.id}`}
                  aria-selected={isActive}
                  aria-controls={`panel-${tab.id}`}
                  tabIndex={isActive ? 0 : -1}
                  onClick={() => selectTab(tab.id)}
                  onKeyDown={(event) => handleKeyDown(event, index)}
                  className={cn(
                    'flex min-h-[44px] shrink-0 items-center gap-2 whitespace-nowrap rounded-sm px-3 text-xs transition-colors lg:min-h-[40px] lg:w-full',
                    // Logical border: bottom on mobile, inline-start on lg (flips in RTL).
                    'border-b-2 border-transparent lg:border-b-0 lg:border-s-2',
                    FOCUS_RING,
                    isActive
                      ? 'border-primary bg-primary/10 font-semibold text-primary'
                      : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
                  )}
                >
                  <Icon size={14} aria-hidden="true" className="shrink-0" />
                  <span>{t(tab.labelKey, tab.defaultLabel)}</span>
                </button>
              );
            })}
          </div>
        </div>
      </aside>

      {/* ============ Main ============ */}
      <main className="min-w-0 flex-1 space-y-4">
        {settingsQuery.isError ? (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
          >
            <span>{t('settings.loadError', 'Could not load memory settings.')}</span>
            <button
              type="button"
              onClick={() => settingsQuery.refetch()}
              className={cn('rounded-sm border border-destructive/40 px-2 py-1 font-medium', FOCUS_RING)}
            >
              {t('common.retry', 'Retry')}
            </button>
          </div>
        ) : null}

        {settingsQuery.isLoading ? (
          <div aria-busy="true" className="h-14 animate-pulse rounded-sm bg-muted/40" />
        ) : settings ? (
          <StatusStrip settings={settings} onSelect={selectTab} />
        ) : null}

        {/* General: MemorySettings (mode, budget, ...) */}
        <TabPanel id="general" active={activeTab}>
          <SettingsForm />
        </TabPanel>

        {/* Search: prerequisite first (embedding model), then the strategy built on it. */}
        <TabPanel id="search" active={activeTab}>
          <MemorySection
            icon={Brain}
            title={t('settings.embedding.cardTitle', 'Embedding model')}
            subtitle={t('settings.embedding.sectionSubtitle')}
            accent="cyan"
            delay={0.05}
          >
            <SettingsLinkCard
              href="/memory/embeddings"
              title={t('settings.embedding.linkTitle')}
              description={embeddingSummary}
            />
          </MemorySection>
          <MemoryRetrievalSettingsForm />
        </TabPanel>

        {/* Automation: owns `ai.enabled`, the extraction/consolidation models, cost, batch. */}
        <TabPanel id="automation" active={activeTab}>
          <AISettingsForm />
          <MemorySection
            icon={ListChecks}
            title={t('settings.sections.relatedPages', 'Related pages')}
            subtitle={t('settings.automationSubtitle', 'Manage extraction jobs and batches')}
            delay={0.15}
          >
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <SettingsLinkCard href="/memory/jobs" title={t('jobs.title', 'Extraction jobs')} />
              <SettingsLinkCard href="/memory/automation/batch" title={t('batch.title', 'Batch extraction')} />
              <SettingsLinkCard href="/memory/diagnostics" title={t('diagnostics.title', 'Diagnostics')} />
            </div>
          </MemorySection>
        </TabPanel>

        {/* Graph & agentic: depends on `ai.enabled` from Automation. */}
        <TabPanel id="agentic" active={activeTab}>
          <AgenticSettingsForm />
        </TabPanel>

        {/* Projects: read-only summary; overrides are edited on the project page. */}
        <TabPanel id="projects" active={activeTab}>
          <MemorySection
            icon={FolderCog}
            title={t('settings.sections.projectOverrides')}
            subtitle={
              overrideEntries.length > 0
                ? t('settings.projects.countSubtitle', {
                    count: overrideEntries.length,
                    defaultValue_one: '{{count}} project with overrides',
                    defaultValue_other: '{{count}} projects with overrides',
                  })
                : t('settings.projectOverridesEmpty')
            }
            accent="purple"
            delay={0.25}
          >
            <p className="mb-3 text-xs text-muted-foreground">
              {t(
                'settings.projects.hint',
                'An override changes only the fields it sets. Everything else follows the global settings. Edit overrides from the project’s own memory page.',
              )}
            </p>
            {settingsQuery.isLoading ? (
              <div className="space-y-2" aria-busy="true">
                {[0, 1].map((i) => (
                  <div key={i} className="h-11 animate-pulse rounded-sm bg-muted/40" />
                ))}
              </div>
            ) : overrideEntries.length === 0 ? (
              <p className="text-xs text-muted-foreground">{t('settings.projectOverridesEmpty')}</p>
            ) : (
              <ul className="space-y-2">
                {overrideEntries.map(([projectId, override]) => {
                  const fieldCount = countOverrideFields(override);
                  return (
                    <li key={projectId}>
                      <SettingsLinkCard
                        href={`/memory/projects/${encodeURIComponent(projectId)}`}
                        title={projectId}
                        titleClassName="truncate font-mono font-semibold"
                        description={t('settings.projects.customFields', {
                          count: fieldCount,
                          defaultValue_one: '{{count}} custom field',
                          defaultValue_other: '{{count}} custom fields',
                        })}
                      />
                    </li>
                  );
                })}
              </ul>
            )}
          </MemorySection>
        </TabPanel>
      </main>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab panel
// ---------------------------------------------------------------------------
// Panels stay mounted (hidden) so unsaved edits survive a tab switch.

function TabPanel({
  id,
  active,
  children,
}: {
  id: TabId;
  active: TabId;
  children: ReactNode;
}) {
  return (
    <div
      role="tabpanel"
      id={`panel-${id}`}
      aria-labelledby={`tab-${id}`}
      hidden={active !== id}
      tabIndex={0}
      className="space-y-6 focus-visible:outline-none"
    >
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Link card (replaces five copy-pasted <Link> blocks)
// ---------------------------------------------------------------------------

function SettingsLinkCard({
  href,
  title,
  description,
  titleClassName,
}: {
  href: string;
  title: string;
  description?: string;
  titleClassName?: string;
}) {
  return (
    <Link
      href={href}
      className={cn(
        'group flex min-h-[44px] items-center justify-between gap-3 rounded-sm border border-border/60 bg-card px-3 py-2 text-xs',
        'transition-colors hover:border-primary/40 hover:bg-muted/40',
        FOCUS_RING,
      )}
    >
      <span className="min-w-0 flex-1">
        <span className={cn('block font-medium text-foreground', titleClassName)}>{title}</span>
        {description ? (
          <span className="block text-[11px] text-muted-foreground">{description}</span>
        ) : null}
      </span>
      {/* The arrow itself is mirrored in RTL, not just its hover nudge. */}
      <ArrowRight
        size={12}
        aria-hidden="true"
        className="shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 rtl:rotate-180 rtl:group-hover:-translate-x-0.5"
      />
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Status strip: what is really running, and why not
// ---------------------------------------------------------------------------
// Mirrors the gating rules in MemoryService:
//   extraction  = ai.enabled AND ai.extraction_enabled AND mode can write
//   embedding   = embedding.enabled AND model_key AND mode can write
//   graph index = ai.enabled AND ai.graph_indexing_enabled
//   vector/hybrid search silently falls back to lexical without embedding

type Tone = 'on' | 'warn' | 'off';

interface StatusItem {
  id: string;
  tab: TabId;
  label: string;
  value: string;
  tone: Tone;
  hint: string;
}

const DOT_CLASS: Record<Tone, string> = {
  on: 'bg-emerald-500',
  warn: 'bg-amber-500',
  off: 'bg-muted-foreground/40',
};

const MODE_LABEL: Record<string, string> = {
  read_write: 'Read & write',
  read_only: 'Read only',
  disabled: 'Off',
};

const RETRIEVAL_LABEL: Record<string, string> = {
  lexical: 'Keyword',
  vector: 'Vector',
  hybrid: 'Hybrid',
  automatic: 'Automatic',
};

function StatusStrip({
  settings,
  onSelect,
}: {
  settings: LooseSettings;
  onSelect: (tab: TabId) => void;
}) {
  const { t } = useTranslation('memory');

  const mode = settings.mode ?? 'disabled';
  const canWrite = mode === 'read_write';
  const ai = settings.ai ?? {};
  const embedding = settings.embedding ?? {};
  const retrieval = settings.retrieval ?? {};
  const retrievalMode = retrieval.mode ?? 'lexical';
  const embeddingReady = !!embedding.enabled && !!embedding.model_key;

  const stateLabel = (tone: Tone) =>
    tone === 'on'
      ? t('settings.status.on', 'On')
      : tone === 'warn'
        ? t('settings.status.needsSetup', 'Needs setup')
        : t('settings.status.off', 'Off');

  const needsWrite = t('settings.status.needsWrite', 'Needs read & write mode.');

  const extractionArmed = !!ai.enabled && !!ai.extraction_enabled;
  const extractionTone: Tone = extractionArmed
    ? canWrite ? 'on' : 'warn'
    : ai.enabled || ai.extraction_enabled ? 'warn' : 'off';

  const embeddingTone: Tone = !embedding.enabled
    ? 'off'
    : embeddingReady && canWrite ? 'on' : 'warn';

  const graphTone: Tone = !ai.graph_indexing_enabled ? 'off' : ai.enabled ? 'on' : 'warn';

  const searchTone: Tone =
    mode === 'disabled'
      ? 'off'
      : retrievalMode !== 'lexical' && !embeddingReady ? 'warn' : 'on';

  const items: StatusItem[] = [
    {
      id: 'mode',
      tab: 'general',
      label: t('settings.status.memory', 'Memory'),
      value: t(`settings.status.mode.${mode}`, MODE_LABEL[mode] ?? mode),
      tone: canWrite ? 'on' : mode === 'read_only' ? 'warn' : 'off',
      hint: canWrite
        ? ''
        : t('settings.status.modeHint', 'New memories are saved and extracted only in read & write mode.'),
    },
    {
      id: 'search',
      tab: 'search',
      label: t('settings.status.search', 'Search'),
      value: t(`settings.status.retrieval.${retrievalMode}`, RETRIEVAL_LABEL[retrievalMode] ?? retrievalMode),
      tone: searchTone,
      hint: t(
        'settings.status.searchHint',
        'Vector and hybrid search need an embedding model. Until then, search falls back to keywords.',
      ),
    },
    {
      id: 'embedding',
      tab: 'search',
      label: t('settings.status.embedding', 'Embedding'),
      value: stateLabel(embeddingTone),
      tone: embeddingTone,
      hint: !embeddingReady
        ? t('settings.status.embeddingHint', 'Choose an embedding model.')
        : needsWrite,
    },
    {
      id: 'extraction',
      tab: 'automation',
      label: t('settings.status.extraction', 'Extraction'),
      value: stateLabel(extractionTone),
      tone: extractionTone,
      hint: extractionArmed
        ? needsWrite
        : t('settings.status.extractionHint', 'Turn on both “AI automation” and “Extraction” in Automation.'),
    },
    {
      id: 'graph',
      tab: 'agentic',
      label: t('settings.status.graph', 'Graph'),
      value: stateLabel(graphTone),
      tone: graphTone,
      hint: t('settings.status.graphHint', 'Graph indexing also needs “AI automation” turned on in Automation.'),
    },
    {
      id: 'agentic',
      tab: 'agentic',
      label: t('settings.status.agentic', 'Agentic search'),
      value: stateLabel(retrieval.agentic_enabled ? 'on' : 'off'),
      tone: retrieval.agentic_enabled ? 'on' : 'off',
      hint: '',
    },
  ];

  const warnings = items.filter((item) => item.tone === 'warn' && item.hint);

  return (
    <section
      aria-label={t('settings.status.title', 'Memory status')}
      className="space-y-2 rounded-sm border border-border/60 bg-card p-3"
    >
      <ul className="flex flex-wrap gap-2">
        {items.map((item) => (
          <li key={item.id}>
            <button
              type="button"
              onClick={() => onSelect(item.tab)}
              className={cn(
                'flex min-h-[32px] items-center gap-2 rounded-sm border border-border/60 px-2.5 text-xs',
                'transition-colors hover:border-primary/40 hover:bg-muted/40',
                FOCUS_RING,
              )}
            >
              <span aria-hidden="true" className={cn('h-2 w-2 rounded-full', DOT_CLASS[item.tone])} />
              <span className="text-muted-foreground">{item.label}</span>
              <span className="font-medium text-foreground">{item.value}</span>
            </button>
          </li>
        ))}
      </ul>

      {/* Reasons are visible text, not tooltips: tooltips do not exist on touch. */}
      {warnings.length > 0 ? (
        <ul className="space-y-1 text-xs text-amber-700 dark:text-amber-400">
          {warnings.map((item) => (
            <li key={item.id}>
              <span className="font-medium">{item.label}:</span> {item.hint}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Helper
// ---------------------------------------------------------------------------
// Counts top-level fields the override sets. If the API serializes overrides
// with defaults, this over-counts: the real fix is `exclude_unset=True` when
// the backend returns `project_overrides`.

function countOverrideFields(override: unknown): number {
  if (!override || typeof override !== 'object') return 0;
  let count = 0;
  for (const [key, value] of Object.entries(override as Record<string, unknown>)) {
    if (key === 'project_overrides') continue;
    if (value === undefined || value === null) continue;
    if (typeof value === 'object' && Object.keys(value as object).length === 0) continue;
    count += 1;
  }
  return count;
}
