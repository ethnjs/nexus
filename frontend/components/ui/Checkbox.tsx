"use client";

// A native checkbox repainted with appearance: none, since its border and unchecked fill aren't stylable.
interface CheckboxProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  locked?: boolean;
  /** Width/height in px. */
  size?: number;
  /** For a checkbox with no visible label of its own, like a grid cell. */
  ariaLabel?: string;
}

export function Checkbox({
  checked,
  onChange,
  locked = false,
  size = 16,
  ariaLabel,
}: CheckboxProps) {
  const color = locked ? "var(--color-text-tertiary)" : "var(--color-text-secondary)";

  return (
    <input
      type="checkbox"
      checked={checked}
      disabled={locked}
      aria-label={ariaLabel}
      onChange={(e) => onChange(e.target.checked)}
      style={{
        appearance: "none",
        WebkitAppearance: "none",
        margin: 0,
        boxSizing: "border-box",
        width: `${size}px`,
        height: `${size}px`,
        // Same pinning as RadioCircle: a flex parent must not grow, shrink,
        // or stretch the box into a rectangle.
        minWidth: `${size}px`,
        minHeight: `${size}px`,
        maxWidth: `${size}px`,
        maxHeight: `${size}px`,
        aspectRatio: "1 / 1",
        alignSelf: "center",
        borderRadius: "4px",
        border: `2px solid ${color}`,
        backgroundColor: checked ? color : "var(--color-surface)",
        backgroundImage: checked ? "var(--image-checkmark)" : "none",
        // Whole px, not 85%: a fractional image inside a fractional-height
        // row rasterises at a different subpixel phase per row, which reads
        // as the tick sitting higher on some rows than others.
        backgroundSize: `${Math.round((size - 4) * 0.85)}px`,
        backgroundPosition: "center",
        backgroundRepeat: "no-repeat",
        cursor: locked ? "not-allowed" : "pointer",
        // Overrides the global :focus-visible ring, which on a box this small
        // reads as a second checkbox around the first.
        outline: "none",
        flex: "0 0 auto",
        transition: "background 120ms ease, border-color 120ms ease",
      }}
    />
  );
}
