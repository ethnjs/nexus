"use client";

import { useRef } from "react";
import { Button } from "@/components/ui/Button";
import { IconUpload } from "@/components/ui/Icons";

interface FileInputProps {
  file: File | null;
  onChange: (file: File | null) => void;
  /** File types the picker offers, as the native `accept` attribute takes them. */
  accept?: string;
  label?: string;
  error?: string;
  helper?: string;
  locked?: boolean;
}

/** A secondary button that opens the native file picker, with the picked file's name beside it. */
export function FileInput({
  file,
  onChange,
  accept,
  label,
  error,
  helper,
  locked,
}: FileInputProps) {
  const input = useRef<HTMLInputElement>(null);
  const note = error ?? helper;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      {label && (
        <span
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
        </span>
      )}
      <div style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
        <Button
          type="button"
          variant="secondary"
          size="md"
          disabled={locked}
          onClick={() => input.current?.click()}
        >
          <IconUpload size={14} /> {file ? "Change file" : "Choose file"}
        </Button>
        <span
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "12px",
            color: file ? "var(--color-text-primary)" : "var(--color-text-tertiary)",
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {file ? file.name : "No file chosen"}
        </span>
      </div>
      <input
        ref={input}
        type="file"
        accept={accept}
        hidden
        onChange={(e) => {
          onChange(e.target.files?.[0] ?? null);
          // Cleared so picking the same file again still fires onChange.
          e.target.value = "";
        }}
      />
      {note && (
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: error ? "var(--color-danger)" : "var(--color-text-tertiary)",
          }}
        >
          {note}
        </span>
      )}
    </div>
  );
}
