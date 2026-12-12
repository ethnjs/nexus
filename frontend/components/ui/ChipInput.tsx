"use client";

import { type ClipboardEvent, type KeyboardEvent, type ReactNode, useId, useState } from "react";
import { Button } from "@/components/ui/Button";
import { IconLock, IconX } from "@/components/ui/Icons";
import table from "@/components/ui/Table.module.css";
import { Tooltip } from "@/components/ui/Tooltip";

export type ChipStatus = "default" | "warning" | "error";
export type ChipInputVariant = "primary" | "secondary" | "transparent";
export type ChipInputSize = "xs" | "sm" | "md" | "lg";

interface ChipInputProps {
  value: string[];
  onChange: (chips: string[]) => void;
  label?: string;
  error?: string;
  placeholder?: string;
  fullWidth?: boolean;
  /** Per-chip styling hook — e.g. flag an invalid or already-known value. Defaults to "default" for every chip. */
  getChipStatus?: (chip: string) => ChipStatus;
  /** Hides the free-text field — chips are still removable via their "x", but new ones can only arrive through onChange from outside (e.g. a picker). For values with no free-text meaning, like role names. */
  disableInput?: boolean;
  /** View-only: the editing affordances are *gone*. No chip "x", no free-text field, no `addButton` — the control reads as a display of values that this surface never edits. For a viewer who will never be allowed to change this. */
  locked?: boolean;
  /** Inert but present: the "x" on each chip and the `addButton` still render, greyed and unclickable, and the field can't be typed in. Says "you could edit this, not right now" — for a control switched off by something else on screen, where hiding the affordances would leave a row that looks broken rather than paused. Distinct from `locked`, which is about permission rather than state. */
  disabled?: boolean;
  /** Per-chip lock, independent of `locked` — chips this returns a reason for show a lock icon (tooltipped with that reason) instead of "x" and can't be removed, while the rest of the chips stay removable. Return undefined for a removable chip. For a reason specific to that chip's value (e.g. a role that ties/outranks the actor), as opposed to `locked`'s blanket "nothing here is editable." */
  chipLockReason?: (chip: string) => string | undefined;
  /** Per-chip hover tooltip — for detail that would overcrowd the chip text itself (e.g. a shift's time range when the chip already shows label + day). Return undefined for a chip with nothing extra to show. */
  getChipTooltip?: (chip: string) => string | undefined;
  /** What a chip shows, when `value` holds keys rather than display text — e.g. ids whose names can repeat. */
  getChipLabel?: (chip: string) => string;
  variant?: ChipInputVariant;
  size?: ChipInputSize;
  /** The chips' and the field's own typeface — "mono" for values that are data
   *  (room numbers, codes), matching Input's prop of the same name. The label
   *  and any error stay sans either way: those are UI text, not values. */
  font?: "sans" | "mono";
  /** Rendered as the last item in the chip row (wraps with the chips), e.g. an "add" popover trigger. */
  addButton?: ReactNode;
  /** `addButton` shows only while the row it's in, or this field, is hovered, or it has focus. */
  addButtonOnHover?: boolean;
  /** Shown muted in place of chips when there are none and there's no text field, e.g. "None". */
  emptyLabel?: string;
  /** Given, a "clear" button sits after `addButton` while there is at least
   *  one chip — for a picker whose chips are unticked one at a time, where
   *  starting over otherwise means as many clicks as there are chips. */
  onClear?: () => void;
  /** Focus the text field on mount — e.g. right after the step that revealed it. */
  autoFocus?: boolean;
  /** Optional control rendered inside each chip, e.g. a status dropdown. */
  renderChipTrailing?: (chip: string) => ReactNode;
  /** Space types a space instead of ending the chip, for phrases. */
  allowSpaces?: boolean;
}

const STATUS_STYLES: Record<ChipStatus, { background: string; color: string; border: string }> = {
  default: {
    background: "var(--color-accent-subtle)",
    color: "var(--color-text-primary)",
    border: "var(--color-border)",
  },
  warning: {
    background: "var(--color-warning-subtle)",
    color: "var(--color-warning)",
    border: "var(--color-warning)",
  },
  error: {
    background: "var(--color-danger-subtle)",
    color: "var(--color-danger)",
    border: "var(--color-danger)",
  },
};

// primary -- var(--color-bg); secondary -- var(--color-surface); transparent -- none.
const VARIANT_BACKGROUND: Record<ChipInputVariant, string> = {
  primary: "var(--color-bg)",
  secondary: "var(--color-surface)",
  transparent: "transparent",
};

// Heights match Input/Button's scale — same size name, same height everywhere.
// minHeight (not height) since chips can wrap to multiple lines.
const SIZE_MAP: Record<ChipInputSize, { minHeight: string; paddingX: string; fontSize: string }> = {
  xs: { minHeight: "26px", paddingX: "6px", fontSize: "12px" },
  sm: { minHeight: "28px", paddingX: "8px", fontSize: "12px" },
  md: { minHeight: "36px", paddingX: "8px", fontSize: "13px" },
  lg: { minHeight: "48px", paddingX: "10px", fontSize: "14px" },
};

// Chips sized to fit inside a bordered field of that size without it growing.
// Only xs/sm need it — a normal 24px chip already fits md/lg — and only for a
// bordered field: a transparent row has no box, so there is no height for its
// chips to fit inside and they keep their natural size.
//   chip  = 14px line + 2 * chipPadY + 2px border
//   field = chip + 2 * fieldPadY + 2px border  (<= minHeight, which then holds)
// 11px text rather than 12: at these sizes the chip is a tag inside a field,
// and 12px made it nearly as loud as the field's own text.
const COMPACT_CHIPS: Partial<Record<ChipInputSize, { fieldPadY: number; chipPadY: number }>> = {
  xs: { fieldPadY: 2, chipPadY: 1 }, // 18px chip in a 26px field
  sm: { fieldPadY: 2, chipPadY: 2 }, // 20px chip in a 28px field
};

// Splits on comma or newline — covers both typed Enter and pasted
// comma/newline-separated lists (e.g. copied from a spreadsheet column).
const SPLIT_PATTERN = /[,\n]+/;

// A chip's own "x" — plain native button (Button.tsx's smallest size is
// 28px with a visible border, too bulky for an inline glyph next to
// chip text) with its own hover background, since browsers give none.
function ChipRemoveButton({ onClick, disabled }: { onClick: () => void; disabled?: boolean }) {
  const [hovered, setHovered] = useState(false);
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        border: "none",
        borderRadius: "var(--radius-sm)",
        background: "transparent",
        padding: "2px",
        color: "inherit",
        cursor: disabled ? "not-allowed" : "pointer",
        opacity: disabled ? 0.4 : 1,
        // A film rather than a fixed background, so it reads on every chip status color.
        boxShadow:
          hovered && !disabled
            ? "inset 0 0 0 999px color-mix(in srgb, var(--color-text-primary) 12%, transparent)"
            : undefined,
        transition: "box-shadow 100ms ease",
      }}
    >
      <IconX size={10} />
    </button>
  );
}

// Generic tag/chip entry — type-and-Enter or paste a comma/newline-separated
// list, chips removable via an "x". Content-agnostic: format validation and
// duplicate/match warnings are the consumer's job via getChipStatus.
export function ChipInput({
  value,
  onChange,
  label,
  error,
  placeholder,
  fullWidth,
  getChipStatus,
  disableInput,
  locked,
  disabled,
  chipLockReason,
  getChipLabel,
  getChipTooltip,
  variant = "primary",
  size = "md",
  font = "sans",
  addButton,
  addButtonOnHover,
  emptyLabel,
  onClear,
  renderChipTrailing,
  autoFocus,
  allowSpaces,
}: ChipInputProps) {
  const inputId = useId();
  const [draft, setDraft] = useState("");
  const sizing = SIZE_MAP[size];
  const compact = variant === "transparent" ? undefined : COMPACT_CHIPS[size];
  // Both stop every write; they differ only in what stays on screen.
  const readOnly = locked || disabled;

  function addChips(raw: string) {
    if (readOnly) return;
    const tokens = raw
      .split(SPLIT_PATTERN)
      .map((t) => t.trim())
      .filter(Boolean);
    if (tokens.length === 0) return;
    const deduped = tokens.filter((t) => !value.includes(t));
    if (deduped.length > 0) onChange([...value, ...deduped]);
  }

  function removeChip(chip: string) {
    // Guarded here rather than only at the "x": Backspace on an empty draft
    // removes the last chip too, and that path bypassed the hidden button.
    if (readOnly) return;
    onChange(value.filter((c) => c !== chip));
  }

  function handleKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" || e.key === "," || (e.key === " " && !allowSpaces)) {
      e.preventDefault();
      addChips(draft);
      setDraft("");
    } else if (e.key === "Backspace" && draft === "" && value.length > 0) {
      removeChip(value[value.length - 1]);
    }
  }

  function handlePaste(e: ClipboardEvent<HTMLInputElement>) {
    const text = e.clipboardData.getData("text");
    if (!SPLIT_PATTERN.test(text)) return;
    e.preventDefault();
    addChips(text);
    setDraft("");
  }

  function handleBlur() {
    if (draft.trim()) {
      addChips(draft);
      setDraft("");
    }
  }

  return (
    <div
      className={addButtonOnHover ? table.revealHost : undefined}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "6px",
        width: fullWidth ? "100%" : undefined,
      }}
    >
      {label && (
        <label
          htmlFor={inputId}
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "11px",
            fontWeight: 600,
            textTransform: "uppercase",
            letterSpacing: "0.07em",
            color: "var(--color-text-tertiary)",
          }}
        >
          {label}
        </label>
      )}

      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "6px",
          padding:
            variant === "transparent" ? "0" : `${compact?.fieldPadY ?? 4}px ${sizing.paddingX}`,
          minHeight: sizing.minHeight,
          boxSizing: "border-box",
          // Disabled darkens to the same fill as a locked Input, so a paused
          // ChipInput beside one reads as the same state. Not for transparent:
          // it has no field to darken, only chips.
          background:
            disabled && variant !== "transparent"
              ? "var(--color-accent-subtle)"
              : VARIANT_BACKGROUND[variant],
          cursor: disabled ? "not-allowed" : undefined,
          border: error
            ? "1px solid var(--color-danger)"
            : variant === "transparent"
              ? "none"
              : "1px solid var(--color-border)",
          borderRadius: "var(--radius-md)",
          width: fullWidth ? "100%" : undefined,
        }}
      >
        {value.map((chip) => {
          const status = getChipStatus?.(chip) ?? "default";
          const styles = STATUS_STYLES[status];
          const lockReason = chipLockReason?.(chip);
          const chipTooltip = getChipTooltip?.(chip);
          const trailing = renderChipTrailing?.(chip);
          // The tighter right padding is there to absorb the "x"/lock glyph's
          // own 2px box. With nothing trailing (locked, no trailing control)
          // that tightening has nothing to absorb and just reads as lopsided.
          const hasTrailing = !locked || !!trailing;
          return (
            <span
              key={chip}
              // Lets a click-through container (a table cell) tell a chip from
              // the bare field around it.
              data-chip
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "5px",
                padding: compact
                  ? hasTrailing
                    ? `${compact.chipPadY}px 6px ${compact.chipPadY}px 8px`
                    : `${compact.chipPadY}px 8px`
                  : hasTrailing
                    ? "3px 6px 3px 9px"
                    : "3px 9px",
                borderRadius: "var(--radius-sm)",
                background: styles.background,
                color: styles.color,
                border: `1px solid ${styles.border}`,
                fontFamily: `var(--font-${font})`,
                fontSize: compact ? "11px" : "12px",
                fontWeight: 500,
                // Pinned only where the height math depends on it.
                lineHeight: compact ? "14px" : undefined,
              }}
            >
              {chipTooltip ? (
                <Tooltip variant="info" message={chipTooltip} showIcon={false}>
                  {getChipLabel?.(chip) ?? chip}
                </Tooltip>
              ) : (
                (getChipLabel?.(chip) ?? chip)
              )}
              {trailing}
              {!locked && lockReason && (
                <Tooltip variant="info" message={lockReason} showIcon={false}>
                  <span
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      padding: "2px",
                      opacity: 0.7,
                    }}
                  >
                    <IconLock size={10} />
                  </span>
                </Tooltip>
              )}
              {!locked && !lockReason && (
                <ChipRemoveButton onClick={() => removeChip(chip)} disabled={disabled} />
              )}
            </span>
          );
        })}
        {!disableInput && !locked && (
          <input
            id={inputId}
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            onBlur={handleBlur}
            disabled={disabled}
            // biome-ignore lint/a11y/noAutofocus: opt-in through the autoFocus prop
            autoFocus={autoFocus}
            placeholder={value.length === 0 ? placeholder : undefined}
            style={{
              // 120px only while empty, to fit the placeholder. With chips in
              // front of it, 120px was wider than the room left on the line,
              // so the field wrapped to a line of its own beside empty space.
              flex: 1,
              minWidth: value.length === 0 ? "120px" : "40px",
              border: "none",
              outline: "none",
              // The native disabled input resets to the default cursor on its
              // own, which would punch a hole in the field's not-allowed one.
              cursor: disabled ? "not-allowed" : undefined,
              background: "transparent",
              fontFamily: `var(--font-${font})`,
              fontSize: sizing.fontSize,
              color: "var(--color-text-primary)",
            }}
          />
        )}
        {/* `locked` drops it; `disabled` keeps it visible but inert. The
            wrapper is what makes that work for an arbitrary caller-supplied
            node — a Popover trigger has no `disabled` of its own to set. */}
        {value.length === 0 && emptyLabel && (disableInput || locked) && (
          <span
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-text-tertiary)",
            }}
          >
            {emptyLabel}
          </span>
        )}
        {!locked &&
          addButton &&
          (disabled ? (
            <span aria-disabled style={{ display: "flex", opacity: 0.4, pointerEvents: "none" }}>
              {addButton}
            </span>
          ) : addButtonOnHover ? (
            <span className={table.revealOnHover}>{addButton}</span>
          ) : (
            addButton
          ))}
        {!locked && onClear && value.length > 0 && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            iconOnly
            onClick={onClear}
            disabled={disabled}
            title="Clear all"
            aria-label="Clear all"
            style={{ flexShrink: 0 }}
          >
            <IconX size={11} />
          </Button>
        )}
      </div>

      {error && (
        <p
          style={{ fontFamily: "var(--font-sans)", fontSize: "13px", color: "var(--color-danger)" }}
        >
          {error}
        </p>
      )}
    </div>
  );
}
