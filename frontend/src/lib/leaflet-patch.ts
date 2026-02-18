import L from "leaflet"

// ---------------------------------------------------------------------------
// Patch Leaflet to tolerate React 19 StrictMode double-mount.
//
// react-leaflet v4 creates the Leaflet map inside a ref callback that
// captures `context === null` via a `useCallback([], ...)` closure.  On
// StrictMode remount the closure fires again with stale `context === null`
// and calls `new L.Map(node)`.  Because React reuses the same DOM node, it
// still carries `_leaflet_id` and Leaflet throws
// "Map container is already initialized".
//
// We patch `_initContainer` to strip the stale `_leaflet_id` **and** remove
// leftover child nodes (tiles, controls) from the previous mount so only a
// single live map is visible.
// ---------------------------------------------------------------------------
type LeafletInternal = {
  _initContainer: (id: string | HTMLElement) => void
}
type LeafletStampedElement = HTMLElement & { _leaflet_id?: number }

const origInitContainer = (L.Map.prototype as unknown as LeafletInternal)._initContainer

if (!((L.Map.prototype as any).__strictModePatched)) {
  ;(L.Map.prototype as unknown as LeafletInternal)._initContainer = function (
    this: LeafletInternal,
    id: string | HTMLElement,
  ) {
    const container: LeafletStampedElement | null =
      typeof id === "string" ? document.getElementById(id) : id
    if (container && container._leaflet_id) {
      delete container._leaflet_id
      while (container.firstChild) {
        container.removeChild(container.firstChild)
      }
    }
    origInitContainer.call(this, id)
  }
  ;(L.Map.prototype as any).__strictModePatched = true
}
