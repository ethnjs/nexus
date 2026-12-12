"use client";

import { useEffect, useMemo, useState } from "react";
import {
  ADMIN_FORM_PANEL_WIDTH,
  AdminFormPanel,
  AdminFormTypeBadge,
  adminFormTournamentLabel,
  FORM_STATUS_BADGE_VARIANT,
} from "@/components/admin/AdminFormPanel";
import { AdminOwnerCell } from "@/components/admin/AdminOwnerCell";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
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
import { formatDates } from "@/lib/tournamentDisplay";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";

const COLUMNS = [
  "minmax(210px, 1.7fr)", // name
  "minmax(220px, 1.6fr)", // tournament — wraps rather than cutting off a long one
  "minmax(160px, 0.8fr)", // dates — wraps like tournament
  "minmax(170px, 0.9fr)", // owner — avatar + gap eat ~32px before the name
  "110px", // status
  "110px", // type
].join(" ");

const MIN_TABLE_WIDTH = 1000;

const CELL_TEXT: React.CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  fontWeight: 400,
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

const WRAP_CELL: React.CSSProperties = {
  ...CELL_TEXT,
  color: "var(--color-text-secondary)",
  whiteSpace: "normal",
  overflowWrap: "break-word",
};

function FormRow({
  form,
  active,
  onOpen,
  onOpenOwner,
}: {
  form: AdminForm;
  active: boolean;
  onOpen: () => void;
  onOpenOwner: (userId: number) => void;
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
      <span style={WRAP_CELL}>{adminFormTournamentLabel(form)}</span>
      <span style={WRAP_CELL}>{formatDates(form.tournament_dates) ?? "—"}</span>
      <AdminOwnerCell owner={form.tournament_owner} onOpen={onOpenOwner} />
      <Badge variant={FORM_STATUS_BADGE_VARIANT[form.status]} style={{ justifySelf: "start" }}>
        {form.status}
      </Badge>
      <AdminFormTypeBadge form={form} style={{ justifySelf: "start" }} />
    </div>
  );
}

export default function AdminFormsPage() {
  const [forms, setForms] = useState<AdminForm[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [panelFormId, setPanelFormId] = useState<string | null>(null);
  // Shares the panel slot with the form preview; opening one closes the other.
  const [ownerUserId, setOwnerUserId] = useState<number | null>(null);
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
    if (ownerUserId !== null) {
      setPanel(
        <AdminUserPanel userId={ownerUserId} onClose={() => setOwnerUserId(null)} />,
        ADMIN_USER_PANEL_WIDTH,
      );
      return;
    }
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
  }, [ownerUserId, panelForm, prevForm, nextForm, setPanel, clearPanel]);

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
              <span>Dates</span>
              <span>Owner</span>
              <span>Status</span>
              <span>Type</span>
            </div>

            {visible.map((f) => (
              <FormRow
                key={f.id}
                form={f}
                active={f.id === panelFormId}
                onOpen={() => {
                  setOwnerUserId(null);
                  setPanelFormId(f.id);
                }}
                onOpenOwner={(userId) => {
                  setPanelFormId(null);
                  setOwnerUserId(userId);
                }}
              />
            ))}
          </div>
        </Card>
      )}
    </>
  );
}
