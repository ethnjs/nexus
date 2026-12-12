"use client";

import { useEffect, useMemo, useState } from "react";
import {
  ADMIN_FORM_PANEL_WIDTH,
  AdminFormPanel,
  adminFormTournamentLabel,
  adminFormType,
  FORM_STATUS_BADGE_VARIANT,
} from "@/components/admin/AdminFormPanel";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconForms, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import table from "@/components/ui/Table.module.css";
import { type AdminForm, ApiError, adminFormsApi } from "@/lib/api";
import { rowActivation } from "@/lib/rowActivation";
import { stickyHeader } from "@/lib/stickyHeader";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";

const COLUMNS = [
  "minmax(240px, 2fr)", // name
  "minmax(200px, 1.5fr)", // tournament
  "110px", // status
  "110px", // type
].join(" ");

const MIN_TABLE_WIDTH = 660;

const CELL_TEXT: React.CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  fontWeight: 400,
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

function FormRow({
  form,
  active,
  onOpen,
}: {
  form: AdminForm;
  active: boolean;
  onOpen: () => void;
}) {
  return (
    <div
      className={table.row}
      data-active={active}
      onClick={onOpen}
      {...rowActivation(onOpen)}
      style={{ cursor: "pointer" }}
    >
      <span style={{ ...CELL_TEXT, fontWeight: 500 }}>{form.name}</span>
      <span style={{ ...CELL_TEXT, color: "var(--color-text-secondary)" }}>
        {adminFormTournamentLabel(form)}
      </span>
      <Badge variant={FORM_STATUS_BADGE_VARIANT[form.status]} style={{ justifySelf: "start" }}>
        {form.status}
      </Badge>
      <Badge variant="default" style={{ justifySelf: "start" }}>
        {adminFormType(form)}
      </Badge>
    </div>
  );
}

export default function AdminFormsPage() {
  const [forms, setForms] = useState<AdminForm[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [panelFormId, setPanelFormId] = useState<string | null>(null);
  const { setPanel, clearPanel } = useSetLayoutPanel();

  useEffect(() => {
    adminFormsApi
      .list()
      .then(setForms)
      .catch((err: unknown) => {
        setForms([]);
        setLoadError(err instanceof ApiError ? err.message : "Couldn't load forms.");
      });
  }, []);

  const visible = useMemo(() => {
    const rows = forms ?? [];
    const query = search.trim().toLowerCase();
    if (!query) return rows;
    return rows.filter(
      (f) =>
        f.name.toLowerCase().includes(query) ||
        adminFormTournamentLabel(f).toLowerCase().includes(query),
    );
  }, [forms, search]);

  // Position in the searched order, so the arrows step through what's on screen.
  const panelIndex = panelFormId === null ? -1 : visible.findIndex((f) => f.id === panelFormId);
  const panelForm = panelIndex >= 0 ? visible[panelIndex] : null;
  const prevForm = panelIndex > 0 ? visible[panelIndex - 1] : null;
  const nextForm =
    panelIndex >= 0 && panelIndex < visible.length - 1 ? visible[panelIndex + 1] : null;

  useEffect(() => clearPanel, [clearPanel]);

  useEffect(() => {
    if (panelForm === null) {
      clearPanel();
      return;
    }
    // Docked rather than floating, so the table moves over instead of being covered.
    setPanel(null, 0, {
      content: (
        <AdminFormPanel
          form={panelForm}
          onClose={() => setPanelFormId(null)}
          onPrev={() => prevForm && setPanelFormId(prevForm.id)}
          onNext={() => nextForm && setPanelFormId(nextForm.id)}
          hasPrev={prevForm !== null}
          hasNext={nextForm !== null}
        />
      ),
      width: ADMIN_FORM_PANEL_WIDTH,
    });
  }, [panelForm, prevForm, nextForm, setPanel, clearPanel]);

  const isFiltered = search.trim() !== "";

  return (
    <>
      <PageHeader heading="Forms" />

      {loadError && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          {loadError}
        </p>
      )}

      <div style={{ marginBottom: "16px" }}>
        <Input
          placeholder="Search form or tournament name"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          onClear={() => setSearch("")}
          icon={<IconSearch size={16} />}
          size="md"
          font="sans"
          variant="secondary"
          fullWidth
        />
      </div>

      {forms === null ? (
        <LoadingState />
      ) : visible.length === 0 ? (
        <Card radius="lg" style={{ padding: "8px 12px" }}>
          <EmptyState
            icon={<IconForms size={26} />}
            title={isFiltered ? "No matching forms" : "No forms yet"}
            description={
              isFiltered
                ? "Try adjusting your search."
                : "Forms created in any tournament will show up here."
            }
          />
        </Card>
      ) : (
        <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
          <div
            className={table.table}
            style={{ gridTemplateColumns: COLUMNS, minWidth: `${MIN_TABLE_WIDTH}px` }}
          >
            <div ref={stickyHeader} className={table.header}>
              <span>Name</span>
              <span>Tournament</span>
              <span>Status</span>
              <span>Type</span>
            </div>

            {visible.map((f) => (
              <FormRow
                key={f.id}
                form={f}
                active={f.id === panelFormId}
                onOpen={() => setPanelFormId(f.id)}
              />
            ))}
          </div>
        </Card>
      )}
    </>
  );
}
