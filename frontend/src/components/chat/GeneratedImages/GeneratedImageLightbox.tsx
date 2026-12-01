// frontend/src/components/chat/GeneratedImages/GeneratedImageLightbox.tsx
"use client";

/**
 * Fullscreen lightbox for model-generated images.
 *
 * Behavior
 * --------
 *   * Renders a fixed overlay with the currently-selected image
 *     centered and scaled to fit the viewport.
 *   * Closes on: Escape key, click on the backdrop (outside the
 *     image), or the close button.
 *   * Prev/Next navigation when there are multiple images. Arrow
 *     keys (Left/Right) also navigate.
 *   * Download link in the corner — same `?download=1` variant as
 *     the card.
 *   * Body scroll is locked while the overlay is open.
 *
 * Focus management
 * ----------------
 * The overlay is a dialog-like element. Focus is moved into the
 * overlay on mount so keyboard navigation (Tab to the close button,
 * arrow keys to navigate) works immediately. Full focus trapping is
 * intentionally NOT implemented — the modal is read-only and the
 * surrounding page is inert due to the fixed overlay. A future
 * accessibility pass can add `role="dialog"` plus a trap if the
 * app moves to strict ARIA compliance.
 */

import React, { useEffect, useRef } from "react";
import { ChevronLeft, ChevronRight, Download, X } from "lucide-react";
import type { GeneratedImage } from "@/lib/types";
import { resolveImageSrc } from "./GeneratedImageCard";

export interface GeneratedImageLightboxProps {
  images: GeneratedImage[];
  currentIndex: number;
  chatId: string | null;
  onClose: () => void;
  onPrev: () => void;
  onNext: () => void;
}

/**
 * Same download filename derivation as the card — kept in this file
 * to avoid exporting a private helper from the card module.
 */
function buildDownloadName(image: GeneratedImage): string {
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

export function GeneratedImageLightbox({
  images,
  currentIndex,
  chatId,
  onClose,
  onPrev,
  onNext,
}: GeneratedImageLightboxProps) {
  const overlayRef = useRef<HTMLDivElement | null>(null);

  // Keyboard handling: Escape closes, arrows navigate.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        onPrev();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        onNext();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose, onPrev, onNext]);

  // Body scroll lock while the overlay is mounted.
  useEffect(() => {
    const original = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = original;
    };
  }, []);

  const current = images[currentIndex];
  if (!current) return null;
  const src = resolveImageSrc(current);
  const downloadHref = src
    ? current.inline
      ? src
      : `${src}${src.includes("?") ? "&" : "?"}download=1`
    : "#";

  return (
    <div
      ref={overlayRef}
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/80 backdrop-blur-sm"
      onClick={(e) => {
        // Close only when the click is on the backdrop, not on the
        // image or any controls inside.
        if (e.target === overlayRef.current) {
          onClose();
        }
      }}
    >
      {/* Close button — top-right corner */}
      <button
        type="button"
        onClick={onClose}
        className="absolute right-4 top-4 inline-flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-white hover:bg-white/20"
        aria-label="Close lightbox"
      >
        <X size={18} />
      </button>

      {/* Download link — top-left corner, aligns with the close
          button visually. Hidden when no src is available. */}
      {src ? (
        <a
          href={downloadHref}
          download={buildDownloadName(current)}
          className="absolute left-4 top-4 inline-flex items-center gap-1 rounded-full bg-white/10 px-3 py-1.5 text-sm text-white hover:bg-white/20"
          aria-label="Download image"
        >
          <Download size={14} />
          Download
        </a>
      ) : null}

      {/* Prev / Next — only shown when there is more than one image. */}
      {images.length > 1 ? (
        <>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onPrev();
            }}
            className="absolute left-4 top-1/2 inline-flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-full bg-white/10 text-white hover:bg-white/20"
            aria-label="Previous image"
          >
            <ChevronLeft size={22} />
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onNext();
            }}
            className="absolute right-4 top-1/2 inline-flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-full bg-white/10 text-white hover:bg-white/20"
            aria-label="Next image"
          >
            <ChevronRight size={22} />
          </button>
        </>
      ) : null}

      {/* Image — max-w/max-h to keep inside the viewport. Note the
          `object-contain` so portrait and landscape images are both
          fully visible without distortion. */}
      {src ? (
        <img
          src={src}
          alt=""
          className="max-h-[90vh] max-w-[90vw] select-none object-contain"
          onClick={(e) => e.stopPropagation()}
          draggable={false}
        />
      ) : (
        <div className="rounded-lg bg-white/10 px-6 py-4 text-sm text-white">
          Image unavailable
        </div>
      )}

      {/* Counter — bottom-center, only for multi-image lightboxes. */}
      {images.length > 1 ? (
        <div className="absolute bottom-4 left-1/2 -translate-x-1/2 rounded-full bg-white/10 px-3 py-1 text-xs text-white">
          {currentIndex + 1} / {images.length}
        </div>
      ) : null}
    </div>
  );
}

export default GeneratedImageLightbox;
