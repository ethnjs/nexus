"use client";

import { type CSSProperties, useCallback, useState } from "react";
import { HoverCard } from "@/components/ui/HoverCard";

const TEXT: CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  lineHeight: 1.4,
  color: "var(--color-text-secondary)",
  whiteSpace: "pre-line",
  overflowWrap: "anywhere",
  textAlign: "left",
};

const CLAMPED: CSSProperties = {
  ...TEXT,
  display: "-webkit-box",
  WebkitBoxOrient: "vertical",
  WebkitLineClamp: 3,
  overflow: "hidden",
  minWidth: 0,
  width: "100%",
};

/** A paragraph answer cut to three lines, with the whole of it on hover once it's cut. */
export function LongTextCell({ text }: { text: string }) {
  const [clamped, setClamped] = useState(false);
  const measure = useCallback((el: HTMLSpanElement | null) => {
    if (!el) return;
    const observer = new ResizeObserver(() => setClamped(el.scrollHeight > el.clientHeight + 1));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const cell = (
    <span ref={measure} style={CLAMPED}>
      {text}
    </span>
  );
  if (!clamped) return cell;
  return (
    <HoverCard width={360} content={<p style={TEXT}>{text}</p>} style={{ width: "100%" }}>
      {cell}
    </HoverCard>
  );
}
