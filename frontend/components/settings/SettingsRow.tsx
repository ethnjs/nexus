import type { CSSProperties, ReactNode } from "react";
import { Card } from "@/components/ui/Card";
import styles from "./Settings.module.css";

interface SettingsRowProps {
  label: ReactNode;
  helper?: ReactNode;
  /** Omit for a row with nothing to control; it then renders no control column. */
  children?: ReactNode;
  /** Marks the label with an asterisk, as Input's `required` does. */
  required?: boolean;
  last?: boolean;
  /** Right-aligns a small control such as a switch or button; it moves left when the row stacks on a phone. */
  alignEnd?: boolean;
  contentStyle?: CSSProperties;
}

export function SettingsRow({
  label,
  helper,
  children,
  required = false,
  last = false,
  alignEnd = false,
  contentStyle,
}: SettingsRowProps) {
  return (
    <div className={last ? `${styles.row} ${styles.rowLast}` : styles.row}>
      <div className={styles.rowLabel}>
        <div className={styles.rowLabelText}>
          {label}
          {required && <span style={{ color: "var(--color-danger)" }}> *</span>}
        </div>
        {helper && <div className={styles.rowHelper}>{helper}</div>}
      </div>
      {/* Label and control stack on a phone — see Settings.module.css. */}
      {children !== undefined && (
        <div
          className={alignEnd ? `${styles.rowControl} ${styles.rowControlEnd}` : styles.rowControl}
          style={contentStyle}
        >
          {children}
        </div>
      )}
    </div>
  );
}

interface SettingsSectionProps {
  title?: string;
  children: ReactNode;
  /** "danger" gives the section a red title and edge tint, for irreversible actions. */
  variant?: "normal" | "danger";
}

export function SettingsSection({ title, children, variant = "normal" }: SettingsSectionProps) {
  const accentColor = variant === "danger" ? "var(--color-danger)" : "var(--color-text-tertiary)";

  return (
    <Card radius="lg" variant={variant} className={styles.section}>
      {title && (
        <div className={styles.sectionTitle} style={{ color: accentColor }}>
          {title}
        </div>
      )}
      <div>{children}</div>
    </Card>
  );
}
