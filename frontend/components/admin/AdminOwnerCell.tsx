"use client";

import type { CSSProperties } from "react";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Badge } from "@/components/ui/Badge";
import type { UserSlim } from "@/lib/api";

const NAME: CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-primary)",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  minWidth: 0,
};

export function ownerName(owner: UserSlim | null): string {
  if (!owner) return "—";
  const name = [owner.first_name, owner.last_name].filter(Boolean).join(" ");
  return name || owner.email;
}

/** A tournament owner in an admin table, opening their profile; a badge once they've deleted their account. */
export function AdminOwnerCell({
  owner,
  onOpen,
}: {
  owner: UserSlim | null;
  onOpen: (userId: number) => void;
}) {
  if (!owner) {
    // Transfer from the tournament's settings.
    return (
      <span>
        <Badge variant="removed">No owner</Badge>
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onOpen(owner.id);
      }}
      title={`${owner.email} — open profile`}
      style={{
        display: "flex",
        alignItems: "center",
        gap: "8px",
        minWidth: 0,
        border: "none",
        background: "transparent",
        padding: 0,
        cursor: "pointer",
        font: "inherit",
        textAlign: "left",
        color: "inherit",
      }}
    >
      {/* "sm" (28px) matches the roster table's avatar. */}
      <AvatarCircle user={owner} size="sm" />
      <span style={NAME}>{ownerName(owner)}</span>
    </button>
  );
}
