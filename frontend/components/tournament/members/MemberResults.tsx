"use client";

import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Modal } from "@/components/ui/Modal";
import table from "@/components/ui/Table.module.css";
import type { MembershipFull } from "@/lib/api";

export interface MemberResultGroup {
  label: string;
  members: MembershipFull[];
}

/** Collects members under their outcome, in the order outcomes first appear after `first`. */
export function groupResults(
  first: string,
  results: { member: MembershipFull; label: string }[],
): MemberResultGroup[] {
  const groups = new Map<string, MembershipFull[]>([[first, []]]);
  for (const { member, label } of results) {
    groups.set(label, [...(groups.get(label) ?? []), member]);
  }
  return [...groups]
    .filter(([, members]) => members.length > 0)
    .map(([label, members]) => ({ label, members }));
}

export function memberName(m: MembershipFull): string {
  return (
    [m.user.first_name, m.user.last_name].filter(Boolean).join(" ") || (m.user.email ?? "No name")
  );
}

/** What a bulk action did, as one table per outcome. */
export function MemberResultsModal({
  title,
  groups,
  onClose,
}: {
  title: string;
  groups: MemberResultGroup[];
  onClose: () => void;
}) {
  return (
    <Modal title={title} onClose={onClose}>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "12px",
            maxHeight: "55vh",
            overflowY: "auto",
          }}
        >
          {groups.map(({ label, members }) => (
            <Card
              key={label}
              radius="lg"
              shadow={false}
              style={{ padding: "0 12px", flexShrink: 0 }}
            >
              <div className={table.table} style={{ gridTemplateColumns: "minmax(0, 1fr)" }}>
                <div className={table.header} style={{ position: "static" }}>
                  <span>
                    {label} ({members.length})
                  </span>
                </div>
                {members.map((m) => (
                  <div key={m.id} className={table.row}>
                    <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                      <AvatarCircle user={m.user} size="sm" />
                      <div style={{ minWidth: 0, fontFamily: "var(--font-sans)" }}>
                        <div
                          style={{
                            fontSize: "13px",
                            fontWeight: 500,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {memberName(m)}
                        </div>
                        <div
                          style={{
                            fontSize: "12px",
                            color: "var(--color-text-secondary)",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {m.user.email ?? "No email"}
                        </div>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          ))}
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <Button type="button" variant="primary" onClick={onClose}>
            Done
          </Button>
        </div>
      </div>
    </Modal>
  );
}
