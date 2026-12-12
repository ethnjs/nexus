"use client";

import { useImportSource } from "@/components/forms/import/importAddon";
import { Card } from "@/components/ui/Card";
import { IconCheck } from "@/components/ui/Icons";
import { ProgressRing } from "@/components/ui/ProgressRing";
import type { AddonAsideProps } from "@/lib/forms/builderAddon";
import { toPlainText } from "@/lib/markdown";
import styles from "./ImportChecklist.module.css";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "12px",
  lineHeight: "16px",
} as const;

/** How many of the source's columns a question reads, each listed by the question reading it,
 *  which a click opens. Also flags a form with no question landing in Account email. */
export function ImportChecklist({ fields, onOpenField }: AddonAsideProps) {
  const source = useImportSource();
  // A column read by a one-column question goes by the question, since a sheet cuts a long
  // question short in its header; a grid's columns keep their own names to tell them apart.
  const readers = new Map<string, { clientKey: string; name: string }>();
  for (const field of fields) {
    const columns = field.import_mapping?.columns ?? [];
    for (const column of columns) {
      if (!readers.has(column.header))
        readers.set(column.header, {
          clientKey: field.clientKey,
          name: columns.length === 1 ? toPlainText(field.label) || column.header : column.header,
        });
    }
  }
  const hasEmail = fields.some((f) => f.import_mapping?.lands_in === "email");
  const mapped = source.headers.filter((h) => readers.has(h)).length;

  if (source.headers.length === 0) return null;

  return (
    <aside className={styles.aside}>
      <Card radius="lg" style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "12px",
            padding: "14px 16px",
            borderBottom: "1px solid var(--color-border)",
          }}
        >
          <ProgressRing
            completed={mapped}
            total={source.headers.length}
            size={36}
            strokeWidth={12}
          />
          <div>
            <div style={{ ...textStyle, fontSize: "13px", fontWeight: 600 }}>Columns read</div>
            <div style={{ ...textStyle, color: "var(--color-text-tertiary)" }}>
              {mapped} of {source.headers.length}
            </div>
          </div>
        </div>
        {!hasEmail && (
          <p
            style={{
              ...textStyle,
              color: "var(--color-danger)",
              padding: "10px 16px 0",
            }}
          >
            No question lands in Account email, so the import can&rsquo;t match anyone.
          </p>
        )}
        <div style={{ overflowY: "auto", padding: "8px" }}>
          {source.headers.map((header) => {
            const reader = readers.get(header);
            return (
              <button
                key={header}
                type="button"
                className={styles.row}
                disabled={!reader}
                onClick={() => reader && onOpenField(reader.clientKey)}
              >
                <span
                  style={{
                    flexShrink: 0,
                    width: "16px",
                    height: "16px",
                    marginTop: "1px",
                    borderRadius: "50%",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    background: reader ? "var(--color-accent)" : "transparent",
                    border: reader ? "none" : "1px solid var(--color-border-strong)",
                    color: "var(--color-surface)",
                  }}
                >
                  {reader && <IconCheck size={10} />}
                </span>
                <span style={{ minWidth: 0 }}>
                  <span
                    style={{
                      ...textStyle,
                      display: "block",
                      color: reader ? "var(--color-text-primary)" : "var(--color-text-secondary)",
                      overflowWrap: "anywhere",
                    }}
                  >
                    {reader?.name ?? header}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </Card>
    </aside>
  );
}
