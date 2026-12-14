"use client";

import { useState } from "react";
import { FieldKeyPopover } from "@/components/forms/builder/FieldKeyPopover";
import { Button } from "@/components/ui/Button";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { IconBranch, IconButton, IconDescription, IconPlus, IconSwap } from "@/components/ui/Icons";
import type { FieldKeyUsage } from "@/lib/api";
import { withoutBranching } from "@/lib/forms/branching";
import { useFieldExtension, useFormBuilderAddon } from "@/lib/forms/builderAddon";
import { customValueCount, withoutCustomValues } from "@/lib/forms/customValues";
import type { EditableField } from "@/lib/forms/editableField";
import { BRANCHING_TYPES, GRID_TYPES, OPTION_BEARING_TYPES } from "@/lib/forms/fieldTypes";

export type ActivePopover = "key" | "addon" | null;

// The one toolbar shared by every field card (field key/presets, add a
// field below, toggle the description input). It's absolutely positioned
// over the expanded card's vertical span and sticky *inside* that span, so
// on a tall card it rides the scroll but can never drift onto a
// neighbouring card. FieldList measures the card and writes top/height onto
// boxRef — imperatively, since re-rendering on every observed resize frame
// would be waste.
export function FieldToolbar({
  boxRef,
  field,
  onFieldChange,
  sharedFieldKeys,
  allFields,
  errors,
  saveAttempt,
  activePopover,
  onActivePopoverChange,
  demandAddon,
  showDescription,
  onAddFieldBelow,
  onToggleDescription,
  displayStyle,
  onToggleDisplayStyle,
}: {
  boxRef: React.RefObject<HTMLDivElement | null>;
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  sharedFieldKeys: FieldKeyUsage[];
  allFields: EditableField[];
  errors: string[];
  saveAttempt: number;
  /** Which popover is open — the key one or the add-on's, never both. Owned
      by the caller so a card's body can pull the add-on's open (an entity
      picker used before the question has a track), and so switching fields
      closes whatever was left open. */
  activePopover: ActivePopover;
  /** Forwarded to the add-on's toolbar — see AddonToolbarProps.demand. */
  demandAddon?: boolean;
  onActivePopoverChange: (popover: ActivePopover) => void;
  showDescription: boolean;
  onAddFieldBelow: () => void;
  onToggleDescription: () => void;
  /** undefined = the expanded field's question_type doesn't support display_style — hides the button. */
  displayStyle: "list" | "buttons" | undefined;
  onToggleDisplayStyle: () => void;
}) {
  const AddonToolbar = useFormBuilderAddon().Toolbar;
  const extension = useFieldExtension(field);
  const [confirmingCustomValuesOff, setConfirmingCustomValuesOff] = useState(false);

  function toggleBranching() {
    if (!field.branchingEnabled) {
      onFieldChange({ branchingEnabled: true });
      return;
    }
    onFieldChange({
      branchingEnabled: false,
      config: { ...field.config, options: withoutBranching(field.config?.options ?? []) },
    });
  }

  const config = field.config ?? {};
  const lostValueCount = GRID_TYPES.includes(field.question_type)
    ? customValueCount(config.rows) + customValueCount(config.columns)
    : customValueCount(config.options);

  function toggleCustomValues() {
    if (!field.customValuesEnabled) {
      onFieldChange({ customValuesEnabled: true });
    } else if (lostValueCount > 0) {
      setConfirmingCustomValuesOff(true);
    } else {
      turnOffCustomValues();
    }
  }

  function turnOffCustomValues() {
    onFieldChange({
      customValuesEnabled: false,
      config: GRID_TYPES.includes(field.question_type)
        ? {
            ...config,
            rows: withoutCustomValues(config.rows ?? []),
            columns: withoutCustomValues(config.columns ?? []),
          }
        : { ...config, options: withoutCustomValues(config.options ?? []) },
    });
  }

  return (
    <div
      ref={boxRef}
      style={{
        position: "absolute",
        left: "100%",
        marginLeft: "10px",
        visibility: "hidden",
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          position: "sticky",
          top: "12px",
          display: "flex",
          flexDirection: "column",
          gap: "6px",
          pointerEvents: "auto",
        }}
      >
        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          title="Add field below"
          onClick={onAddFieldBelow}
        >
          <IconPlus size={14} />
        </Button>
        <Button
          type="button"
          variant={showDescription ? "primary" : "secondary"}
          size="sm"
          iconOnly
          title="Toggle description"
          onClick={onToggleDescription}
        >
          <IconDescription size={14} />
        </Button>
        <FieldKeyPopover
          field={field}
          onFieldChange={onFieldChange}
          sharedFieldKeys={sharedFieldKeys}
          allFields={allFields}
          errors={errors}
          saveAttempt={saveAttempt}
          open={activePopover === "key"}
          onOpenChange={(open) => onActivePopoverChange(open ? "key" : null)}
        />
        {AddonToolbar && (
          <AddonToolbar
            field={field}
            onFieldChange={onFieldChange}
            allFields={allFields}
            errors={errors}
            saveAttempt={saveAttempt}
            demand={!!demandAddon}
            open={activePopover === "addon"}
            onOpenChange={(open) => onActivePopoverChange(open ? "addon" : null)}
          />
        )}
        {displayStyle && (
          <Button
            type="button"
            variant={displayStyle === "buttons" ? "primary" : "secondary"}
            size="sm"
            iconOnly
            title={displayStyle === "buttons" ? "Show as list" : "Show as buttons"}
            onClick={onToggleDisplayStyle}
          >
            <IconButton size={14} />
          </Button>
        )}
        {BRANCHING_TYPES.includes(field.question_type) && extension.allowsBranching !== false && (
          <Button
            type="button"
            variant={field.branchingEnabled ? "primary" : "secondary"}
            size="sm"
            iconOnly
            title={field.branchingEnabled ? "Disable branching" : "Enable branching"}
            onClick={toggleBranching}
          >
            <IconBranch size={14} />
          </Button>
        )}
        {(OPTION_BEARING_TYPES.includes(field.question_type) ||
          GRID_TYPES.includes(field.question_type)) &&
          extension.allowsCustomValues !== false && (
            <Button
              type="button"
              variant={field.customValuesEnabled ? "primary" : "secondary"}
              size="sm"
              iconOnly
              title={field.customValuesEnabled ? "Turn off custom values" : "Set custom values"}
              onClick={toggleCustomValues}
            >
              <IconSwap size={14} />
            </Button>
          )}
      </div>
      {confirmingCustomValuesOff && (
        <ConfirmModal
          title="Turn off custom values?"
          description={`${lostValueCount} ${lostValueCount === 1 ? "value" : "values"} will reset to ${lostValueCount === 1 ? "its label" : "their labels"}. Turning custom values back on won't restore ${lostValueCount === 1 ? "it" : "them"}.`}
          confirmLabel="Turn off"
          onConfirm={async () => turnOffCustomValues()}
          onClose={() => setConfirmingCustomValuesOff(false)}
        />
      )}
    </div>
  );
}
