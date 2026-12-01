// frontend/src/components/chat/GeneratedImages/GeneratedImageCard.tsx
"use client";

/**
 * Single-image card for the GeneratedImages grid.
 *
 * Behavior
 * --------
 *   * Renders the image inside a rounded card with `overflow-hidden`
 *     and a subtle border. Loading state shows a neutral skeleton;
 *     load failure shows a compact error placeholder.
 *   * Hovering reveals a small action bar with "Open" and "Download"
 *     icons. On touch devices the action bar is always visible.
 *   * Clicking the image (or "Open") calls `onClick` — the parent
 *     opens the lightbox.
 *   * "Download" uses an `<a download>` with `href` pointing at the
 *     backend's `?download=1` variant. This is the only place where
 *     the query param is used.
 *
 * Resolution strategy
 * -------------------
 * The `src` resolution is delegated to `resolveImageSrc` below so
 * the same rules apply to the lightbox.
 *
 * When neither `url` nor `file_id` yields a usable source, the card
 * falls back to an error state immediately. This is the exact
 * degradation contract documented in `ImageOutputPayload` in the
 * backend — the frontend never attempts to reconstruct bytes it
 * does not have.
 *
 * Retry on 404
 * ------------
 * The backend emits `image_output` BEFORE the file is fully written
 * to the media store, so the very first `img` request frequently
 * hits a 404. Instead of surfacing "Image unavailable" (which forced
 * the user to press F5 once the file appeared), the card retries
 * automatically with exponential backoff (500ms → 4s, up to 5
 * retries). Each retry appends a `?v=N` cache-buster so a 404
 * response cannot be re-served from a transient proxy/browser cache.
 * Only after all retries are exhausted does the card show the
 * "unavailable" placeholder, which now includes a manual Retry
 * button as a last resort.
 */

import React, {
  useState,
  useEffect,
  useRef,
  useCallback,
} from "react";
import {
  Download,
  ExternalLink,
  Image as ImageIcon,
  RotateCw,
} from "lucide-react";
import type { GeneratedImage } from "@/lib/types";

export interface GeneratedImageCardProps {
  image: GeneratedImage;
  chatId: string | null;
  onClick: () => void;
}

/**
 * Resolve the display URL for a generated image.
 *
 * Returns `null` when the image cannot be rendered — the caller
 * shows an error placeholder in that case.
 */
export function resolveImageSrc(image: GeneratedImage): string | null {
  if (image.inline && image.data_base64) {
    // Inline degradation path. Build a data URI. `mime_type` may be
    // an octet-stream sentinel from an incomplete backend payload;
    // the browser will still attempt to decode the base64 as an
    // image and fire onError if it cannot.
    const mime = image.mime_type || "image/png";
    return `data:${mime};base64,${image.data_base64}`;
  }
  if (image.url) {
    // Backend-provided URL — preferred over derivation so that a
    // future change to the media route does not require a frontend
    // update.
    return image.url;
  }
  if (image.file_id) {
    // Fallback derivation. Matches the endpoint mounted in
    // `omweb/main.py` at `/api/generated-media/{file_id}`.
    return `/api/generated-media/${encodeURIComponent(image.file_id)}`;
  }
  return null;
}

/**
 * Build a friendly download filename. Falls back to a generic
 * "generated_image.{ext}" when the backend did not provide a name.
 */
function buildDownloadName(image: GeneratedImage): string {
  // Prefer a filename the backend already sanitized (if any) — the
  // artifact record does not currently carry one, so we derive from
  // mime_type. This keeps the download name stable and predictable.
  const extFromMime =
    image.mime_type === "image/png"
      ? "png"
      : image.mime_type === "image/jpeg"
      ? "jpg"
      : image.mime_type === "image/webp"
      ? "webp"
      : image.mime_type === "image/gif"
      ? "gif"
      : "png";
  const shortId = (image.image_id || "image").slice(0, 8);
  return `generated_${shortId}.${extFromMime}`;
}

// Retry policy: initial attempt + up to MAX_RETRIES automatic
// retries with exponential backoff. This smooths over the window
// between the backend emitting `image_output` and the artifact
// actually landing on disk (the media route 404s until then).
// Without this, the card would show "Image unavailable" on the
// first miss and require a manual F5.
const MAX_RETRIES = 5;
const BASE_DELAY_MS = 500;
const MAX_DELAY_MS = 4000;

function retryDelay(attempt: number): number {
  return Math.min(BASE_DELAY_MS * Math.pow(2, attempt), MAX_DELAY_MS);
}

export function GeneratedImageCard({
  image,
  chatId,
  onClick,
}: GeneratedImageCardProps) {
  const [hasError, setHasError] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Reset state when the image identity changes. Parent keys by
  // `image_id` so a new image normally mounts a fresh component,
  // but this guard also protects hot-reload and future callers that
  // reuse a single card instance for different images.
  useEffect(() => {
    setHasError(false);
    setIsLoading(true);
    setRetryAttempt(0);
    if (retryTimerRef.current) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    return () => {
      if (retryTimerRef.current) {
        clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
    };
  }, [image.image_id]);

  const baseSrc = resolveImageSrc(image);

  // `src` includes a cache-buster once a retry has been scheduled.
  // The first attempt uses the clean URL so backends that key
  // strongly on `file_id` (no query tolerance) still work on the
  // happy path. Data URIs must never be mutated.
  const src =
    baseSrc && !image.inline && retryAttempt > 0
      ? `${baseSrc}${baseSrc.includes("?") ? "&" : "?"}v=${retryAttempt}`
      : baseSrc;

  // Download URL always uses the base path with `?download=1` —
  // the cache-buster must not leak into the downloaded filename.
  const downloadHref = baseSrc
    ? image.inline
      ? baseSrc
      : `${baseSrc}${baseSrc.includes("?") ? "&" : "?"}download=1`
    : "#";

  const downloadName = buildDownloadName(image);

  const handleError = useCallback(() => {
    if (retryAttempt < MAX_RETRIES) {
      // Stay in the loading state — the spinner keeps spinning so
      // the user knows the card is still working, not broken.
      // Flipping `hasError` here would produce the old "unavailable
      // until F5" behavior.
      const delay = retryDelay(retryAttempt);
      retryTimerRef.current = setTimeout(() => {
        retryTimerRef.current = null;
        setRetryAttempt((n) => n + 1);
      }, delay);
    } else {
      setIsLoading(false);
      setHasError(true);
    }
  }, [retryAttempt]);

  const handleLoad = useCallback(() => {
    if (retryTimerRef.current) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    setIsLoading(false);
    setHasError(false);
    // Deliberately keep `retryAttempt` so the successful cache-buster
    // URL remains in place. Resetting it would re-request the base
    // URL — which may still be cached as a 404 by a transient proxy.
  }, []);

  const handleManualRetry = useCallback(() => {
    setHasError(false);
    setIsLoading(true);
    setRetryAttempt((n) => n + 1);
  }, []);

  return (
    <div
      className="group relative overflow-hidden rounded-xl border border-border bg-muted/30"
      style={{
        // Reserve layout space when dimensions are known so the grid
        // does not jump when the image decodes.
        aspectRatio:
          image.width && image.height
            ? `${image.width} / ${image.height}`
            : undefined,
      }}
    >
      {hasError || !src ? (
        <div className="flex aspect-[4/3] w-full flex-col items-center justify-center gap-2 p-4 text-center text-xs text-muted-foreground">
          <ImageIcon size={20} />
          <span>Image unavailable</span>
          {baseSrc ? (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                handleManualRetry();
              }}
              className="mt-1 inline-flex items-center gap-1 rounded-md border border-border bg-background px-2 py-1 text-[11px] font-medium text-foreground hover:bg-muted"
            >
              <RotateCw size={11} />
              Retry
            </button>
          ) : null}
        </div>
      ) : (
        <>
          {isLoading ? (
            <div className="flex aspect-[4/3] w-full flex-col items-center justify-center gap-2">
              <div className="h-6 w-6 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-muted-foreground" />
              <span className="text-[11px] text-muted-foreground">
                Loading image…
              </span>
            </div>
          ) : null}
          <img
            src={src}
            alt=""
            className={`w-full h-auto max-h-auto object-contain cursor-zoom-in transition-opacity ${
              isLoading ? "opacity-0 absolute inset-0" : "opacity-100"
            }`}
            loading="lazy"
            decoding="async"
            onLoad={handleLoad}
            onError={handleError}
            onClick={onClick}
          />

          {/* Action bar: visible on hover / focus. Rendered on top of
              the image; parent `group` class drives the `opacity-*`
              transition. On touch devices the buttons remain
              tappable because the anchor still has explicit
              hit-targets. */}
          <div
            className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center justify-end gap-1
                       bg-gradient-to-t from-black/60 to-transparent p-2
                       opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100"
          >
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onClick();
              }}
              className="pointer-events-auto inline-flex items-center gap-1 rounded-md bg-background/90 px-2 py-1 text-xs font-medium text-foreground shadow hover:bg-background"
              aria-label="Open image"
            >
              <ExternalLink size={12} />
              Open
            </button>
            <a
              href={downloadHref}
              download={downloadName}
              onClick={(e) => e.stopPropagation()}
              className="pointer-events-auto inline-flex items-center gap-1 rounded-md bg-background/90 px-2 py-1 text-xs font-medium text-foreground shadow hover:bg-background"
              aria-label="Download image"
            >
              <Download size={12} />
              Save
            </a>
          </div>
        </>
      )}

      {/* Caption: shows the model that produced the image, in small
          text, at the bottom-left. Hidden for historical turns whose
          metadata is not always populated. */}
      {image.model ? (
        <div className="pointer-events-none absolute left-2 top-2 rounded bg-black/50 px-1.5 py-0.5 text-[10px] text-white/90">
          {image.model}
        </div>
      ) : null}
    </div>
  );
}

export default GeneratedImageCard;
