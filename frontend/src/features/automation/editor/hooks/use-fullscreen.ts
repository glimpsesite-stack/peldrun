// frontend/src/features/automation/editor/hooks/use-fullscreen.ts

"use client";

/**
 * Small wrapper around the browser Fullscreen API.
 *
 * The Fullscreen API is NOT the same as the F11 key — F11 is
 * browser-controlled and cannot be triggered from JS, while the
 * Fullscreen API requests that an element fill the screen (like a
 * video player). For an editor, the API is preferable because it
 * leaves the browser's own chrome (tabs, address bar) visible only
 * on hover/leave, giving the workflow more room without trapping
 * the user.
 *
 * The hook tracks whether the current document is in fullscreen
 * state so the toggle button can render the correct icon, and it
 * gracefully handles browsers that reject the request (e.g. when
 * not triggered by a user gesture — we always call it from onClick
 * so this path is defensive only).
 */

import { useCallback, useEffect, useState } from "react";

export interface UseFullscreenResult {
  isFullscreen: boolean;
  toggle: () => Promise<void>;
  /** True if the API is available at all in this browser. */
  isSupported: boolean;
}

export function useFullscreen(): UseFullscreenResult {
  const [isFullscreen, setIsFullscreen] = useState(false);

  useEffect(() => {
    if (typeof document === "undefined") return;

    const handler = () => {
      setIsFullscreen(Boolean(document.fullscreenElement));
    };

    document.addEventListener("fullscreenchange", handler);
    // Sync initial state (e.g. user navigated away and back).
    handler();

    return () => {
      document.removeEventListener("fullscreenchange", handler);
    };
  }, []);

  const toggle = useCallback(async () => {
    if (typeof document === "undefined") return;

    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await document.documentElement.requestFullscreen();
      }
    } catch {
      // Some browsers reject exitFullscreen if the element was
      // never fullscreened (race with a previous exit). Swallow —
      // the UI state is already synced by the `fullscreenchange`
      // listener above, so nothing else is required.
    }
  }, []);

  const isSupported =
    typeof document !== "undefined" &&
    typeof document.documentElement?.requestFullscreen === "function";

  return { isFullscreen, toggle, isSupported };
}
