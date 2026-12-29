"use client";

import { useEffect, useState } from "react";
import { AnnouncementPreview } from "@/components/admin/AnnouncementPreview";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconMail } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { Modal } from "@/components/ui/Modal";
import table from "@/components/ui/Table.module.css";
import { CELL_TEXT } from "@/components/ui/TwoLines";
import { type Announcement, ApiError, adminAnnouncementsApi } from "@/lib/api";
import { nameParts } from "@/lib/personDisplay";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime } from "@/lib/timeFormat";

const PAGE_SIZE = 50;

// Subject / Sent by / Time
const ROW_COLUMNS = "minmax(200px, 3fr) minmax(130px, 1fr) minmax(172px, auto)";

/** Every announcement sent, each of which opens as the email people got. */
export function Announcements() {
  const [announcements, setAnnouncements] = useState<Announcement[] | null>(null);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Announcement | null>(null);

  useEffect(() => {
    let current = true;
    adminAnnouncementsApi
      .list({ limit: PAGE_SIZE })
      .then((page) => {
        if (!current) return;
        setAnnouncements(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (current) setError(e instanceof ApiError ? e.message : "Failed to load announcements.");
      });
    return () => {
      current = false;
    };
  }, []);

  async function handleLoadMore() {
    if (nextBeforeId === null) return;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await adminAnnouncementsApi.list({ limit: PAGE_SIZE, before_id: nextBeforeId });
      setAnnouncements((prev) => [...(prev ?? []), ...page.items]);
      setNextBeforeId(page.next_before_id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed to load more announcements.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <>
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

      {announcements === null ? (
        !error && <LoadingState />
      ) : announcements.length === 0 ? (
        <EmptyState
          card
          icon={<IconMail size={28} />}
          title="No announcements yet"
          description="Announcements emailed to every active user show up here."
        />
      ) : (
        <>
          <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
            <div className={table.table} style={{ gridTemplateColumns: ROW_COLUMNS }}>
              <div ref={stickyHeader} className={table.header}>
                <span>Subject</span>
                <span>Sent by</span>
                <span>Time</span>
              </div>
              {announcements.map((row) => (
                <div
                  key={row.id}
                  className={`${table.row} ${table.clickable}`}
                  onClick={() => setOpen(row)}
                >
                  <button
                    type="button"
                    title={row.subject}
                    style={{
                      ...CELL_TEXT,
                      padding: 0,
                      border: "none",
                      background: "none",
                      textAlign: "left",
                      color: "var(--color-text-primary)",
                      cursor: "pointer",
                    }}
                  >
                    {row.subject}
                  </button>
                  <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
                    <AvatarCircle user={nameParts(row.sender_name)} size="xs" />
                    <span style={CELL_TEXT}>{row.sender_name ?? "Deleted user"}</span>
                  </div>
                  <span style={{ ...CELL_TEXT, fontFamily: "var(--font-mono)", fontSize: "12px" }}>
                    {formatDateTime(row.created_at)}
                  </span>
                </div>
              ))}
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

      {open && (
        <Modal title={open.subject} width={640} showClose onClose={() => setOpen(null)}>
          {/* Holds the frame's place while it loads. */}
          <div
            style={{
              height: "min(600px, 70vh)",
              border: "1px solid var(--color-border)",
              borderRadius: "var(--radius-md)",
              overflow: "hidden",
              background: "var(--color-bg)",
            }}
          >
            <AnnouncementPreview
              content={open}
              style={{ display: "block", width: "100%", height: "100%", border: 0 }}
            />
          </div>
        </Modal>
      )}
    </>
  );
}
