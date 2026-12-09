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

  // [HYDRATION FIX]
  //
  // ``isSupported`` MUST start as ``false`` during both server
  // rendering and the client's first hydration render. On the
  // server ``document`` does not exist; on the client's first
  // render ``document`` does exist but any DOM-dependent state
  // has not yet been derived.
  //
  // If we computed ``isSupported`` eagerly as a plain const (as
  // the pre-fix code did), the server would render ``false`` and
  // the client's hydration render would render ``true`` — a
  // structural mismatch that React reports as a hydration error:
  //
  //     Hydration failed because the server rendered HTML
  //     didn't match the client.
  //
  // The visible symptom was the fullscreen toggle ``<Button>``
  // popping into the editor header after the first paint. It
  // forced React to abandon server HTML and rebuild the whole
  // ``EditorContent`` subtree on the client — a costly and
  // visible flash on every navigation to the workflow editor.
  //
  // Fix: start the flag at ``false`` and promote it to ``true``
  // inside ``useEffect`` — which only runs on the client, after
  // hydration has completed. The server render, the client's
  // hydration render, and any earlier frame all agree on
  // ``false``. The button then appears one tick later, matching
  // the browser capability exactly.
  const [isSupported, setIsSupported] = useState(false);

  useEffect(() => {
    if (typeof document === "undefined") return;

    // Capability probe: not every browser implements the
    // Fullscreen API (older iOS Safari, some embedded webviews).
    // We surface the result as state so the caller's conditional
    // render is hydration-safe.
    const supported =
      typeof document.documentElement?.requestFullscreen === "function";
    setIsSupported(supported);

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

  return { isFullscreen, toggle, isSupported };
}
