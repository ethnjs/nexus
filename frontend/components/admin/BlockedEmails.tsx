"use client";

import { useEffect, useRef, useState } from "react";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
import { AllowEmailModal } from "@/components/admin/AllowEmailModal";
import { EmailStatusBadge } from "@/components/tournament/settings/EmailStatusBadge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconMail, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { LogPerson } from "@/components/ui/LogRow";
import table from "@/components/ui/Table.module.css";
import { CELL_TEXT } from "@/components/ui/TwoLines";
import { blockedEmailDetail } from "@/lib/adminEmails";
import { ApiError, adminEmailsApi, type BlockedEmail } from "@/lib/api";
import { nameParts } from "@/lib/personDisplay";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime } from "@/lib/timeFormat";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";

const PAGE_SIZE = 50;

// Address / Reason / Details / Account / Time / Allow
const ROW_COLUMNS =
  "minmax(170px, 1.5fr) 96px minmax(150px, 1.2fr) minmax(120px, 1fr) minmax(172px, auto) auto";

/** Every address that bounced or reported spam, each of which can be allowed again. */
export function BlockedEmails() {
  const [emails, setEmails] = useState<BlockedEmail[] | null>(null);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [allowing, setAllowing] = useState<BlockedEmail | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  // Changes with the search, so a load it interrupted is dropped.
  const loadId = useRef(0);

  const { setPanel, clearPanel } = useSetLayoutPanel();
  const [panelUserId, setPanelUserId] = useState<number | null>(null);

  useEffect(() => {
    if (panelUserId === null) {
      clearPanel();
      return;
    }
    setPanel(
      <AdminUserPanel userId={panelUserId} onClose={() => setPanelUserId(null)} />,
      ADMIN_USER_PANEL_WIDTH,
    );
  }, [panelUserId, setPanel, clearPanel]);
  useEffect(() => clearPanel, [clearPanel]);

  useEffect(() => {
    const id = ++loadId.current;
    setNextBeforeId(null);
    setError(null);
    adminEmailsApi
      .listBlocked({ limit: PAGE_SIZE, q: query })
      .then((page) => {
        if (id !== loadId.current) return;
        setEmails(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setError(e instanceof ApiError ? e.message : "Failed to load blocked addresses.");
      });
  }, [query]);

  async function handleLoadMore() {
    if (nextBeforeId === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await adminEmailsApi.listBlocked({
        limit: PAGE_SIZE,
        before_id: nextBeforeId,
        q: query,
      });
      if (id !== loadId.current) return;
      setEmails((prev) => [...(prev ?? []), ...page.items]);
      setNextBeforeId(page.next_before_id);
    } catch (e) {
      if (id !== loadId.current) return;
      setError(e instanceof ApiError ? e.message : "Failed to load more addresses.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <>
      <div style={{ marginBottom: "14px" }}>
        <Input
          aria-label="Search blocked addresses"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          onClear={() => setSearch("")}
          placeholder="Search addresses and account names"
          icon={<IconSearch size={14} />}
          font="sans"
          variant="secondary"
          size="md"
          fullWidth
        />
      </div>

      {error && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          {error}
        </p>
      )}

      {emails === null ? (
        !error && <LoadingState />
      ) : emails.length === 0 ? (
        <EmptyState
          card
          icon={<IconMail size={28} />}
          title={query ? "No matching addresses" : "No bounces or complaints"}
          description={
            query
              ? "No blocked addresses match your search."
              : "Addresses that bounce or report NEXUS as spam will show up here."
          }
        />
      ) : (
        <>
          <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
            <div className={table.table} style={{ gridTemplateColumns: ROW_COLUMNS }}>
              <div ref={stickyHeader} className={table.header}>
                <span>Address</span>
                <span>Reason</span>
                <span>Details</span>
                <span>Account</span>
                <span>Time</span>
                <span />
              </div>
              {emails.map((row) => {
                const { account } = row;
                return (
                  <div key={row.id} className={table.row}>
                    <span
                      title={row.email}
                      style={{ ...CELL_TEXT, color: "var(--color-text-primary)" }}
                    >
                      {row.email}
                    </span>
                    <EmailStatusBadge status={row.reason === "bounce" ? "bounced" : "complained"} />
                    <span style={{ ...CELL_TEXT, whiteSpace: "normal" }}>
                      {blockedEmailDetail(row)}
                    </span>
                    {account ? (
                      <span style={CELL_TEXT}>
                        <LogPerson
                          user={nameParts(account.name)}
                          name={account.name ?? row.email}
                          onOpen={() => setPanelUserId(account.id)}
                        />
                      </span>
                    ) : (
                      <span style={{ ...CELL_TEXT, color: "var(--color-text-tertiary)" }}>
                        No account
                      </span>
                    )}
                    <span
                      style={{ ...CELL_TEXT, fontFamily: "var(--font-mono)", fontSize: "12px" }}
                    >
                      {formatDateTime(row.created_at)}
                    </span>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      title="Allow email again"
                      onClick={() => setAllowing(row)}
                    >
                      Allow
                    </Button>
                  </div>
                );
              })}
            </div>
          </Card>

          {nextBeforeId !== null && (
            <div style={{ display: "flex", justifyContent: "center", marginTop: "14px" }}>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                loading={loadingMore}
                onClick={handleLoadMore}
              >
                Load more
              </Button>
            </div>
          )}
        </>
      )}

      {allowing && (
        <AllowEmailModal
          email={allowing.email}
          reason={allowing.reason}
          onAllow={async () => {
            await adminEmailsApi.allowBlocked(allowing.id);
            setEmails((prev) => prev?.filter((row) => row.id !== allowing.id) ?? null);
          }}
          onClose={() => setAllowing(null)}
        />
      )}
    </>
  );
}
