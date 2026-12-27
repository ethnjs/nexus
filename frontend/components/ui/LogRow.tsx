"use client";

import { type ComponentType, type ReactNode, useState } from "react";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { IconChevronRight } from "@/components/ui/Icons";
import type { AuditLogTone } from "@/lib/auditLogIcons";
import { formatDateTime, formatRelativeTime } from "@/lib/timeFormat";
import styles from "./LogRow.module.css";

const ICON_COLORS: Record<AuditLogTone, { color: string; background: string }> = {
  added: { color: "var(--color-success)", background: "var(--color-success-subtle)" },
  removed: { color: "var(--color-danger)", background: "var(--color-danger-subtle)" },
  neutral: { color: "var(--color-text-secondary)", background: "var(--color-accent-subtle)" },
};

/** Someone named in a log row, as a button when `onOpen` is given. */
export function LogPerson({
  user,
  name,
  title,
  onOpen,
}: {
  user: { first_name?: string | null; last_name?: string | null };
  name: string;
  title?: string;
  onOpen?: () => void;
}) {
  const person = (
    <span
      title={title}
      style={{ display: "inline-flex", alignItems: "center", gap: "5px", verticalAlign: "bottom" }}
    >
      <AvatarCircle user={user} size="2xs" />
      <strong>{name}</strong>
    </span>
  );
  if (!onOpen) return person;
  return (
    <button
      type="button"
      className={styles.person}
      onClick={(e) => {
        e.stopPropagation();
        onOpen();
      }}
    >
      {person}
    </button>
  );
}

/** One line of an activity log, which opens to its details when it has any. */
export function LogRow({
  icon: [Icon, tone],
  label,
  details,
  at,
  isLast,
  children,
}: {
  icon: [ComponentType<{ size?: number }>, AuditLogTone];
  /** Names the icon. */
  label: string;
  details?: ReactNode;
  at: string;
  isLast: boolean;
  children: ReactNode;
}) {
  const [hovered, setHovered] = useState(false);
  const [expanded, setExpanded] = useState(false);

  return (
    <div
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onClick={() => details && setExpanded((v) => !v)}
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "10px",
        padding: "10px 12px",
        borderBottom: isLast ? "none" : "1px solid var(--color-border)",
        background: hovered ? "var(--color-bg)" : "transparent",
        transition: "background 100ms ease",
        cursor: details ? "pointer" : "default",
        fontFamily: "var(--font-sans)",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          width: "16px",
          height: "24px",
          flexShrink: 0,
          color: "var(--color-text-tertiary)",
        }}
      >
        {details && (
          <IconChevronRight
            size={12}
            style={{ transform: expanded ? "rotate(90deg)" : "rotate(0deg)" }}
          />
        )}
      </div>
      <div
        role="img"
        aria-label={label}
        title={label}
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          width: "24px",
          height: "24px",
          borderRadius: "50%",
          flexShrink: 0,
          ...ICON_COLORS[tone],
        }}
      >
        <Icon size={12} />
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div
          style={{
            fontSize: "13px",
            lineHeight: "24px",
            color: "var(--color-text-primary)",
            overflowWrap: "break-word",
          }}
        >
          {children}
        </div>
        {expanded && details && (
          <div
            style={{
              margin: "8px 0 4px",
              fontSize: "12px",
              lineHeight: "20px",
              color: "var(--color-text-secondary)",
            }}
          >
            {details}
          </div>
        )}
      </div>
      <span
        title={formatDateTime(at)}
        style={{
          fontSize: "12px",
          lineHeight: "24px",
          color: "var(--color-text-tertiary)",
          whiteSpace: "nowrap",
          flexShrink: 0,
        }}
      >
        {formatRelativeTime(at)}
      </span>
    </div>
  );
}
