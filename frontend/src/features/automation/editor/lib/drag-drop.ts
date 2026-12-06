// frontend/src/features/automation/editor/lib/drag-drop.ts

/**
 * Shared MIME type for node drag operations.
 *
 * Browsers require a custom MIME type when using `dataTransfer` for
 * drag-and-drop so that drops from outside sources (files, links,
 * text selections) are not accidentally accepted by the canvas.
 *
 * Using a vendor-prefixed `application/x-...` type also ensures
 * external drags cannot spoof a payload — the value can only be set
 * programmatically by our own `NodeLibrary` drag handler.
 */

export const DND_MIME_TYPE = "application/x-peldrun-node-type";
