// frontend/src/components/chat/GeneratedImages/index.tsx
"use client";

/**
 * Grid renderer for MODEL-GENERATED images (Phase 6).
 *
 * Responsibilities
 * ----------------
 *   * Render a responsive grid of generated images with per-image
 *     hover affordances (download, expand).
 *   * Open a fullscreen lightbox on click, with prev/next navigation
 *     when there are multiple images.
 *   * Fall back gracefully on load errors — an image that fails to
 *     load must NOT break the surrounding message or other images.
 *
 * Design decisions
 * ----------------
 *   * Rendered as a SIBLING of `<ChatDeliverable>` (not inside it)
 *     so the deliverable's markdown pipeline stays untouched. The
 *     visual result — text first, images below — matches
 *     ChatGPT / Gemini image-output UX.
 *
 *   * Two URL sources:
 *       - `image.url` when the backend provided one
 *       - `/api/generated-media/{file_id}` otherwise (derived)
 *     Falling back to a derived URL means the component works even
 *     before Phase 4's endpoint is deployed — the img's onError
 *     handler then hides the broken image without crashing.
 *
 *   * Inline degradation (`inline === true` + `data_base64`):
 *     rendered as a data URI. Such images live only for the current
 *     tab — a refresh loses them. This matches the backend
 *     persistence contract.
 *
 *   * Single image → full-width card (min height ~180px). Multiple
 *     images → 2-col grid on desktop, 1-col on mobile.
 *
 *   * Keyed by `image_id` (stable across SSE reconnects).
 *
 *   * No global state, no dependencies beyond `lucide-react` for
 *     icons and Tailwind for styling. Same constraints as the rest
 *     of `components/chat/`.
 */

import React, { useCallback, useState } from "react";
import type { GeneratedImage } from "@/lib/types";
import { GeneratedImageCard } from "./GeneratedImageCard";
import { GeneratedImageLightbox } from "./GeneratedImageLightbox";

export interface GeneratedImagesProps {
  /** Model-generated images for this turn, in response order. */
  images: GeneratedImage[];
  /** Chat id, used for download filenames and future telemetry. */
  chatId?: string | null;
  /**
   * Optional caption shown above the grid.
   *
   * When omitted, no header is rendered — the grid sits flush below
   * the deliverable text, which is the common case.
   */
  caption?: string;
}

export function GeneratedImages({
  images,
  chatId,
  caption,
}: GeneratedImagesProps) {
  // Lightbox state: null = closed, integer = index of the image to
  // show. Using an index (rather than an id) keeps prev/next simple
  // and stable, because images are order-preserving.
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);

  const openLightbox = useCallback((index: number) => {
    setLightboxIndex(index);
  }, []);

  const closeLightbox = useCallback(() => {
    setLightboxIndex(null);
  }, []);

  const goPrev = useCallback(() => {
    setLightboxIndex((prev) => {
      if (prev === null) return prev;
      if (images.length === 0) return null;
      return (prev - 1 + images.length) % images.length;
    });
  }, [images.length]);

  const goNext = useCallback(() => {
    setLightboxIndex((prev) => {
      if (prev === null) return prev;
      if (images.length === 0) return null;
      return (prev + 1) % images.length;
    });
  }, [images.length]);

  if (!images || images.length === 0) {
    return null;
  }

  const isSingle = images.length === 1;
  // Tight responsive grid: single image spans full width, multiple
  // images stack 2-col on >=sm and 1-col on mobile. `auto-rows` and
  // `aspect` constraints are applied per-card so mixed portrait and
  // landscape images render at native ratio (see GeneratedImageCard).
  const gridClass = isSingle
    ? "grid grid-cols-1 gap-3"
    : "grid grid-cols-1 sm:grid-cols-2 gap-3";

  return (
    <>
      <div className="pt-1">
        {caption ? (
          <div className="mb-2 text-xs text-muted-foreground">{caption}</div>
        ) : null}

        <div className={gridClass}>
          {images.map((image, index) => (
            <GeneratedImageCard
              key={image.image_id}
              image={image}
              chatId={chatId ?? null}
              onClick={() => openLightbox(index)}
            />
          ))}
        </div>
      </div>

      {lightboxIndex !== null && (
        <GeneratedImageLightbox
          images={images}
          currentIndex={lightboxIndex}
          chatId={chatId ?? null}
          onClose={closeLightbox}
          onPrev={goPrev}
          onNext={goNext}
        />
      )}
    </>
  );
}

export default GeneratedImages;
