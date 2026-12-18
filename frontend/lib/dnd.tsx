"use client";

import {
  type CollisionDetection,
  type DraggableSyntheticListeners,
  DragOverlay,
  type DragOverlayProps,
  getScrollableAncestors,
  type Modifier,
  MouseSensor,
  type SensorDescriptor,
  type SensorOptions,
  TouchSensor,
  useDndContext,
  useDndMonitor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  type PointerEvent,
  type TouchEvent,
  type TouchEventHandler,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useIsClient } from "@/lib/useIsClient";

/** How far outside a drag context's drop targets the pointer can be and still drop. */
const DROP_REACH = 48;

// A PointerSensor can't tell a 4px touch drag from the start of a scroll, so touch holds instead.
export function useListSensors<T extends SensorOptions>(...extra: SensorDescriptor<T>[]) {
  return useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 4 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 200, tolerance: 8 } }),
    ...extra,
  );
}

/**
 * Splits a draggable's listeners so a touch hold works anywhere on the row
 * (`rowListeners`) while the mouse and keyboard stay on the grip (`gripListeners`).
 */
export function splitDragListeners(listeners: DraggableSyntheticListeners) {
  const { onTouchStart, ...gripListeners } = listeners ?? {};
  const rowListeners: { onTouchStart?: TouchEventHandler } = onTouchStart
    ? {
        onTouchStart: (e: TouchEvent) => {
          // A hold in the field being edited is for its caret, selection, and paste.
          const field = (e.target as Element).closest("input, textarea, [contenteditable]");
          if (field && field === document.activeElement) return;
          onTouchStart(e);
        },
      }
    : {};
  return { rowListeners, gripListeners };
}

/** Hover handlers for a hover-only grip that a tap doesn't reveal. */
export function gripRevealProps(setHovered: (hovered: boolean) => void) {
  return {
    onPointerEnter: (e: PointerEvent) => setHovered(e.pointerType !== "touch"),
    onPointerLeave: () => setHovered(false),
  };
}

/** Wraps a collision detector so a pointer far from every visible drop target hits nothing. */
export function withinReach(detect: CollisionDetection): CollisionDetection {
  return (args) => {
    const pointer = args.pointerCoordinates;
    if (!pointer) return detect(args);
    // Rows scrolled out of their list's box don't count toward "near".
    const node = args.droppableContainers[0]?.node.current;
    const scroller = node ? getScrollableAncestors(node, 1)[0] : undefined;
    const visible =
      scroller && scroller !== document.scrollingElement
        ? scroller.getBoundingClientRect()
        : { top: 0, left: 0, bottom: window.innerHeight, right: window.innerWidth };
    let top = Infinity;
    let left = Infinity;
    let bottom = -Infinity;
    let right = -Infinity;
    for (const rect of args.droppableRects.values()) {
      top = Math.min(top, rect.top);
      left = Math.min(left, rect.left);
      bottom = Math.max(bottom, rect.bottom);
      right = Math.max(right, rect.right);
    }
    top = Math.max(top, visible.top);
    left = Math.max(left, visible.left);
    bottom = Math.min(bottom, visible.bottom);
    right = Math.min(right, visible.right);
    const near =
      pointer.x >= left - DROP_REACH &&
      pointer.x <= right + DROP_REACH &&
      pointer.y >= top - DROP_REACH &&
      pointer.y <= bottom + DROP_REACH;
    return near ? detect(args) : [];
  };
}

function preventEscape(e: KeyboardEvent) {
  // dnd-kit still cancels the drag on it; this keeps a surrounding modal open.
  if (e.key === "Escape") e.preventDefault();
}

let touchDragActive = false;
let resizeHeldBack = false;
let resizeGuarded = false;

// dnd-kit cancels on any resize, which drops a touch drag as the phone keyboard
// closes. Listeners on window run in the order they were added, so this has to be
// added before a sensor adds its own at touchstart: on mount, once for the page.
// That holds back every other resize listener too, so the drag's end replays it.
function guardTouchDragOnResize() {
  if (resizeGuarded) return;
  resizeGuarded = true;
  window.addEventListener("resize", (e) => {
    if (!touchDragActive) return;
    e.stopImmediatePropagation();
    resizeHeldBack = true;
  });
}

/** The drag overlay for sortable lists: portaled, with the drop or cancel cursor set page-wide. */
export function ListDragOverlay(props: DragOverlayProps) {
  const mounted = useIsClient();
  const { active, over, activatorEvent, droppableContainers, measureDroppableContainers } =
    useDndContext();
  const dragging = active !== null;
  const [origin, setOrigin] = useState({ x: 0, y: 0 });
  const probeRef = useRef<HTMLDivElement>(null);

  const cursor = !dragging ? null : over ? "drop" : "cancel";
  useEffect(() => {
    if (!cursor) return;
    const root = document.documentElement;
    root.dataset.listDrag = cursor;
    return () => {
      delete root.dataset.listDrag;
    };
  }, [cursor]);

  const latest = useRef({ droppableContainers, measureDroppableContainers });
  useLayoutEffect(() => {
    latest.current = { droppableContainers, measureDroppableContainers };
  });

  const touchDrag = dragging && activatorEvent?.type === "touchstart";

  useLayoutEffect(() => {
    if (!dragging) return;
    // Where WebKit puts a fixed box's (0, 0) while the phone keyboard has panned the viewport.
    const measure = () => {
      const r = probeRef.current?.getBoundingClientRect();
      setOrigin((prev) =>
        r && (r.left !== prev.x || r.top !== prev.y) ? { x: r.left, y: r.top } : prev,
      );
      const { droppableContainers, measureDroppableContainers } = latest.current;
      measureDroppableContainers([...droppableContainers.keys()]);
    };
    const viewport = window.visualViewport;
    const remeasure = () => measure();
    measure();
    window.addEventListener("keydown", preventEscape, true);
    window.addEventListener("scroll", remeasure, { passive: true });
    viewport?.addEventListener("resize", remeasure, { passive: true });
    viewport?.addEventListener("scroll", remeasure, { passive: true });
    return () => {
      window.removeEventListener("keydown", preventEscape, true);
      window.removeEventListener("scroll", remeasure);
      viewport?.removeEventListener("resize", remeasure);
      viewport?.removeEventListener("scroll", remeasure);
      setOrigin({ x: 0, y: 0 });
    };
  }, [dragging]);

  useEffect(guardTouchDragOnResize, []);
  useEffect(() => {
    if (!touchDrag) return;
    touchDragActive = true;
    return () => {
      touchDragActive = false;
      if (resizeHeldBack) {
        resizeHeldBack = false;
        window.dispatchEvent(new Event("resize"));
      }
    };
  }, [touchDrag]);

  const modifiers = useMemo<Modifier[]>(
    () => [
      ({ transform }) => ({ ...transform, x: transform.x - origin.x, y: transform.y - origin.y }),
    ],
    [origin],
  );

  if (!mounted) return null;
  return createPortal(
    <>
      {dragging && (
        <div ref={probeRef} style={{ position: "fixed", top: 0, left: 0 }} aria-hidden />
      )}
      <DragOverlay modifiers={modifiers} {...props} />
    </>,
    document.body,
  );
}

/** A ListDragOverlay showing a copy of the dragged row, for lists with no overlay content of their own. */
export function DragGhost() {
  const { droppableContainers, draggableNodes } = useDndContext();
  const [clone, setClone] = useState<HTMLElement | null>(null);

  useDndMonitor({
    onDragStart({ active }) {
      const node =
        droppableContainers.get(active.id)?.node.current ??
        draggableNodes.get(active.id)?.node.current;
      if (!node) return;
      const copy = node.cloneNode(true) as HTMLElement;
      copy.style.opacity = "";
      copy.style.transform = "";
      copy.style.transition = "";
      setClone(copy);
    },
    onDragEnd: () => setClone(null),
    onDragCancel: () => setClone(null),
  });

  return (
    <ListDragOverlay dropAnimation={null}>
      {clone && (
        <div
          inert
          ref={(host) => host?.replaceChildren(clone)}
          style={{ boxShadow: "var(--shadow-lg)", borderRadius: "var(--radius-md)" }}
        />
      )}
    </ListDragOverlay>
  );
}
