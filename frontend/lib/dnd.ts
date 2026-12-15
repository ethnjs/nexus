import type { Modifiers } from "@dnd-kit/core";
import { restrictToFirstScrollableAncestor, restrictToVerticalAxis } from "@dnd-kit/modifiers";

// Bounded by the scroll container, not the parent element: roles and filter rows move between groups.
export const verticalListModifiers: Modifiers = [
  restrictToVerticalAxis,
  restrictToFirstScrollableAncestor,
];
