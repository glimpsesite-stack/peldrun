// frontend/src/features/automation/lib/format.ts

/**
 * Display helpers shared across the automation UI.
 *
 * Everything here is pure and side-effect free. Timestamps are ISO
 * strings (UTC); this module renders them in the user's locale.
 */

/** Absolute date+time, e.g. "Dec 6, 2026, 14:32". */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Short absolute date, e.g. "Dec 6, 2026". */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
  });
}

/**
 * Relative time, e.g. "5m ago" / "in 3h". Falls back to absolute
 * formatting beyond ~1 week so the UI stays readable for old data.
 */
export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;

  const diffMs = Date.now() - date.getTime();
  const isFuture = diffMs < 0;
  const absSec = Math.abs(Math.round(diffMs / 1000));

  const suffix = isFuture ? "from now" : "ago";
  if (absSec < 5) return "just now";
  if (absSec < 60) return `${absSec}s ${suffix}`;
  if (absSec < 3600) return `${Math.round(absSec / 60)}m ${suffix}`;
  if (absSec < 86400) return `${Math.round(absSec / 3600)}h ${suffix}`;
  if (absSec < 604800) return `${Math.round(absSec / 86400)}d ${suffix}`;
  return formatDate(iso);
}

/** Duration, e.g. "1m 23s", "2.5h", "450ms". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "—";
  }
  const abs = Math.abs(seconds);
  if (abs < 1) return `${Math.round(abs * 1000)}ms`;
  if (abs < 60) {
    const value = Math.round(abs * 10) / 10;
    return `${value}s`;
  }
  if (abs < 3600) {
    const minutes = Math.floor(abs / 60);
    const secs = Math.round(abs % 60);
    return secs === 0 ? `${minutes}m` : `${minutes}m ${secs}s`;
  }
  const hours = Math.floor(abs / 3600);
  const minutes = Math.round((abs % 3600) / 60);
  return minutes === 0 ? `${hours}h` : `${hours}h ${minutes}m`;
}

/** Human-friendly integer, e.g. "1,234". */
export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value.toLocaleString();
}

/** Byte size, e.g. "1.5 MB". */
export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB", "PB"];
  let scaled = value / 1024;
  let unitIndex = 0;
  while (scaled >= 1024 && unitIndex < units.length - 1) {
    scaled /= 1024;
    unitIndex++;
  }
  return `${scaled.toFixed(scaled >= 10 ? 0 : 1)} ${units[unitIndex]}`;
}

/** Short identifier, e.g. "abc12…xy34z". */
export function truncateId(id: string | null | undefined, head = 8): string {
  if (!id) return "—";
  if (id.length <= head * 2 + 1) return id;
  return `${id.slice(0, head)}…${id.slice(-head)}`;
}

/** "WAITING_APPROVAL" -> "Waiting approval". */
export function humanizeStatus(status: string | null | undefined): string {
  if (!status) return "—";
  const spaced = status.replace(/_/g, " ").toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** Trailing word — used to render "5 runs" / "1 run". */
export function pluralize(
  count: number,
  singular: string,
  plural = `${singular}s`,
): string {
  return count === 1 ? singular : plural;
}
