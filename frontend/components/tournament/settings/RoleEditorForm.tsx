"use client";

import { useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { DeleteRoleModal } from "@/components/tournament/settings/DeleteRoleModal";
import { Button } from "@/components/ui/Button";
import { Dropdown } from "@/components/ui/Dropdown";
import { Input } from "@/components/ui/Input";
import { Switch } from "@/components/ui/Switch";
import { Tooltip } from "@/components/ui/Tooltip";
import { ALL_PERMISSIONS, PERMISSION_INFO, type Permission, type Role } from "@/lib/api";
import { EXTERNAL_SYSTEMS, type ExternalRoleValues } from "@/lib/exports/externalSystems";

export interface RoleDraft extends ExternalRoleValues {
  label: string;
  permissions: Permission[];
}

const PERMISSION_GRANT_LOCK_REASON = "You can't grant a permission you don't hold.";

// "" stands in for null: Dropdown values are strings.
const NONE = "";

interface RoleEditorFormProps {
  tournamentId: number;
  role: Role;
  draft: RoleDraft;
  setDraft: (roleId: number, patch: Partial<RoleDraft>) => void;
  locked: boolean;
  /** False for a permission the viewer can't add; one the saved role already has stays switchable. */
  canGrantPermission: (p: Permission) => boolean;
  memberCount: number;
  onDeleted: () => void;
  /** Set for a role that hasn't been created yet — removing it is local, so no modal and no DELETE. */
  onDiscard?: () => void;
}

export function RoleEditorForm({
  tournamentId,
  role,
  draft,
  setDraft,
  locked,
  canGrantPermission,
  memberCount,
  onDeleted,
  onDiscard,
}: RoleEditorFormProps) {
  const [showDelete, setShowDelete] = useState(false);

  function togglePermission(p: Permission) {
    setDraft(role.id, {
      permissions: draft.permissions.includes(p)
        ? draft.permissions.filter((x) => x !== p)
        : [...draft.permissions, p],
    });
  }

  return (
    <div>
      <SettingsSection title="Details">
        <SettingsRow label="Name" last>
          <Input
            fullWidth
            charset="alpha"
            locked={locked}
            value={draft.label}
            onChange={(e) => setDraft(role.id, { label: e.target.value })}
          />
        </SettingsRow>
      </SettingsSection>

      <SettingsSection title="Permissions">
        {ALL_PERMISSIONS.map((p, i) => {
          const ungrantable = !locked && !canGrantPermission(p) && !role.permissions.includes(p);
          const toggle = (
            <Switch
              checked={draft.permissions.includes(p)}
              onChange={() => togglePermission(p)}
              locked={locked || ungrantable}
            />
          );
          return (
            <SettingsRow
              key={p}
              label={PERMISSION_INFO[p].label}
              helper={PERMISSION_INFO[p].description}
              last={i === ALL_PERMISSIONS.length - 1}
              alignEnd
            >
              {ungrantable ? (
                <Tooltip variant="info" message={PERMISSION_GRANT_LOCK_REASON} showIcon={false}>
                  {toggle}
                </Tooltip>
              ) : (
                toggle
              )}
            </SettingsRow>
          );
        })}
      </SettingsSection>

      {EXTERNAL_SYSTEMS.map((system) => (
        <SettingsSection key={system.field} title={system.label}>
          <SettingsRow
            label={`${system.label} role`}
            helper={`Maps this role to a ${system.label} role.`}
            last
          >
            <Dropdown
              fullWidth
              locked={locked}
              value={draft[system.field] ?? NONE}
              onChange={(value) => setDraft(role.id, { [system.field]: value || null })}
              options={[
                { value: NONE, label: "None" },
                ...Object.entries(system.roles).map(([value, info]) => ({
                  value,
                  label: info.label,
                })),
              ]}
            />
          </SettingsRow>
        </SettingsSection>
      ))}

      {!locked && (
        <SettingsSection title="Danger Zone" variant="danger">
          <SettingsRow
            label={onDiscard ? "Discard role" : "Delete role"}
            helper={
              onDiscard
                ? "This role hasn't been created yet, so discarding removes it right away."
                : memberCount > 0
                  ? `${memberCount} member${memberCount === 1 ? "" : "s"} will lose this role.`
                  : "No members currently hold this role."
            }
            last
            alignEnd
          >
            <Button
              type="button"
              variant="secondary"
              size="md"
              onClick={() => (onDiscard ? onDiscard() : setShowDelete(true))}
              style={{ color: "var(--color-danger)" }}
            >
              {onDiscard ? "Discard" : "Delete"}
            </Button>
          </SettingsRow>
        </SettingsSection>
      )}

      {showDelete && (
        <DeleteRoleModal
          tournamentId={tournamentId}
          roleId={role.id}
          roleLabel={role.label}
          membersAffected={memberCount}
          onClose={() => setShowDelete(false)}
          onDeleted={onDeleted}
        />
      )}
    </div>
  );
}
