import {
  type CollisionDetection,
  type DraggableSyntheticListeners,
  DragOverlay,
  type DragOverlayProps,
  MouseSensor,
  TouchSensor,
  useDndContext,
  useDndMonitor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { type PointerEvent, type TouchEventHandler, useEffect, useState } from "react";

/**
 * Mouse drags after 4px of travel. Touch drags after a 200ms press: a 4px threshold can't tell a
 * drag from the start of a scroll, so a flick scrolls and a hold drags.
 */
export function useListSensors() {
  return useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 4 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 200, tolerance: 6 } }),
  );
}

/**
 * Touch can press and hold anywhere on a row, since a tap stays a tap. Mouse and keyboard stay on
 * the grip, where a press-and-drag can't be mistaken for selecting text in the row's inputs.
 */
export function splitDragListeners(listeners: DraggableSyntheticListeners) {
  const { onTouchStart, ...gripListeners } = listeners ?? {};
  const rowListeners: { onTouchStart?: TouchEventHandler } = onTouchStart
    ? { onTouchStart: onTouchStart as TouchEventHandler }
    : {};
  return { rowListeners, gripListeners };
}

/** Hover handlers for a row that reveals its grip on hover. Touch is ignored: a tap would leave the grip showing, and touch drags by holding the row. */
export function gripRevealProps(setHovered: (hovered: boolean) => void) {
  return {
    onPointerEnter: (e: PointerEvent) => setHovered(e.pointerType !== "touch"),
    onPointerLeave: () => setHovered(false),
  };
}

const DROP_REACH = 48;

/** Reports no drop target once the pointer is more than DROP_REACH px outside every droppable, so releasing there cancels. */
export function withinReach(detect: CollisionDetection): CollisionDetection {
  return (args) => {
    const pointer = args.pointerCoordinates;
    if (!pointer) return detect(args);
    let top = Infinity;
    let bottom = -Infinity;
    let left = Infinity;
    let right = -Infinity;
    for (const rect of args.droppableRects.values()) {
      top = Math.min(top, rect.top);
      bottom = Math.max(bottom, rect.bottom);
      left = Math.min(left, rect.left);
      right = Math.max(right, rect.right);
    }
    const inReach =
      pointer.y >= top - DROP_REACH &&
      pointer.y <= bottom + DROP_REACH &&
      pointer.x >= left - DROP_REACH &&
      pointer.x <= right + DROP_REACH;
    return inReach ? detect(args) : [];
  };
}

/** A DragOverlay that also sets the page's cursor mid-drag: not-allowed where releasing would cancel. */
export function DropCursorOverlay(props: DragOverlayProps) {
  const { active, over } = useDndContext();
  const cursor = !active ? null : over ? "drop" : "cancel";
  useEffect(() => {
    if (!cursor) return;
    document.documentElement.dataset.dragCursor = cursor;
    return () => {
      delete document.documentElement.dataset.dragCursor;
    };
  }, [cursor]);
  return <DragOverlay {...props} />;
}

/**
 * A DragOverlay showing a snapshot of the dragged row, so the row can follow the cursor anywhere
 * without stretching its scroll container. Render it inside the DndContext.
 */
export function DragGhost() {
  const { droppableContainers, draggableNodes } = useDndContext();
  const [ghost, setGhost] = useState<HTMLElement | null>(null);

  useDndMonitor({
    onDragStart({ active }) {
      // The droppable node is the whole row; a drag handle's draggable node can be just the grip.
      const source =
        droppableContainers.get(active.id)?.node.current ??
        draggableNodes.get(active.id)?.node.current;
      if (!source) return;
      const clone = source.cloneNode(true) as HTMLElement;
      // The source may already carry its own dragging styles.
      clone.style.opacity = "";
      clone.style.transform = "";
      clone.style.transition = "";
      setGhost(clone);
    },
  });

  return (
    <DropCursorOverlay>
      {ghost && (
        <div
          inert
          style={{ boxShadow: "var(--shadow-lg)", borderRadius: "var(--radius-md)" }}
          ref={(host) => host?.replaceChildren(ghost)}
        />
      )}
    </DropCursorOverlay>
  );
}
