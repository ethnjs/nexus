"use client";

import type { ReactNode } from "react";
import { IconCheckCircle, IconInfo, IconWarning, IconX, IconXCircle } from "@/components/ui/Icons";
import styles from "./Banner.module.css";

// error = something failed (x icon); danger = a red warning about something
// to fix (triangle icon).
type BannerVariant = "success" | "error" | "danger" | "warning" | "info";

export interface BannerProps {
  variant: BannerVariant;
  message: string;
  /** Optional ReactNode rendered to the right of the message — e.g. a Button */
  action?: ReactNode;
  /** If provided, shows a dismiss (✕) button */
  onDismiss?: () => void;
}

const variantTokens: Record<
  BannerVariant,
  {
    bg: string;
    border: string;
    iconColor: string;
    icon: ReactNode;
    dismissHoverBg: string;
  }
> = {
  success: {
    bg: "var(--color-surface)",
    border: "var(--color-success)",
    iconColor: "var(--color-success)",
    icon: <IconCheckCircle size={20} />,
    dismissHoverBg: "color-mix(in srgb, var(--color-success) 12%, transparent)",
  },
  error: {
    bg: "var(--color-danger-subtle)",
    border: "var(--color-danger)",
    iconColor: "var(--color-danger)",
    icon: <IconXCircle size={20} />,
    dismissHoverBg: "color-mix(in srgb, var(--color-danger) 12%, transparent)",
  },
  danger: {
    bg: "var(--color-danger-subtle)",
    border: "var(--color-danger)",
    iconColor: "var(--color-danger)",
    icon: <IconWarning size={20} />,
    dismissHoverBg: "color-mix(in srgb, var(--color-danger) 12%, transparent)",
  },
  warning: {
    bg: "var(--color-warning-subtle)",
    border: "var(--color-warning)",
    iconColor: "var(--color-warning)",
    icon: <IconWarning size={20} />,
    dismissHoverBg: "color-mix(in srgb, var(--color-warning) 12%, transparent)",
  },
  info: {
    bg: "var(--color-surface)",
    border: "var(--color-border-strong)",
    iconColor: "var(--color-text-secondary)",
    icon: <IconInfo size={20} />,
    dismissHoverBg: "color-mix(in srgb, var(--color-text-primary) 6%, transparent)",
  },
};

export function Banner({ variant, message, action, onDismiss }: BannerProps) {
  const t = variantTokens[variant];

  return (
    <div
      className={styles.banner}
      style={{
        background: t.bg,
        border: `1px solid ${t.border}`,
        ["--dismiss-hover-bg" as string]: t.dismissHoverBg,
      }}
    >
      {/* Icon */}
      <span className={styles.icon} style={{ color: t.iconColor }}>
        {t.icon}
      </span>

      {/* Message */}
      <span className={styles.message}>{message}</span>

      {/* Optional action slot */}
      {action && <div className={styles.action}>{action}</div>}

      {/* Optional dismiss */}
      {onDismiss && (
        <button type="button" onClick={onDismiss} aria-label="Dismiss" className={styles.dismiss}>
          <IconX />
        </button>
      )}
    </div>
  );
}
