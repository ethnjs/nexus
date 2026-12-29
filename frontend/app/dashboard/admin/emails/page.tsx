"use client";

import { useCallback, useEffect, useState } from "react";
import { AnnouncementModal } from "@/components/admin/AnnouncementModal";
import { Announcements } from "@/components/admin/Announcements";
import { BlockedEmails } from "@/components/admin/BlockedEmails";
import { SentEmails } from "@/components/admin/SentEmails";
import { EmailUsageBar } from "@/components/tournament/EmailUsageBar";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { IconPlus } from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import { TabStrip } from "@/components/ui/TabStrip";
import { adminEmailsApi, type EmailUsageCount } from "@/lib/api";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

type Tab = "sent" | "announcements" | "blocked";

export default function AdminEmailsPage() {
  const [tab, setTab] = useState<Tab>("sent");
  const [composing, setComposing] = useState(false);
  // Remounts the open tab, which loads its rows once.
  const [sentKey, setSentKey] = useState(0);
  const [usage, setUsage] = useState<EmailUsageCount | null>(null);
  const [usageFailed, setUsageFailed] = useState(false);

  const loadUsage = useCallback(() => {
    adminEmailsApi
      .usage()
      .then((loaded) => {
        setUsage(loaded);
        setUsageFailed(false);
      })
      .catch(() => setUsageFailed(true));
  }, []);
  useEffect(loadUsage, [loadUsage]);
  useRefetchOnFocus(loadUsage);

  return (
    <div>
      <PageHeader
        heading="Emails"
        action={
          <Button type="button" onClick={() => setComposing(true)}>
            <IconPlus size={14} /> New announcement
          </Button>
        }
      />
      {usage && (
        <Card radius="lg" style={{ padding: "18px 28px", marginBottom: "24px" }}>
          <EmailUsageBar usage={usage} />
        </Card>
      )}
      {usageFailed && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          Failed to load email usage.
        </p>
      )}
      <TabStrip<Tab>
        tabs={[
          { key: "sent", label: "Sent" },
          { key: "announcements", label: "Announcements" },
          { key: "blocked", label: "Bounces and complaints" },
        ]}
        activeKey={tab}
        onChange={setTab}
      />
      {tab === "sent" && <SentEmails key={sentKey} />}
      {tab === "announcements" && <Announcements key={sentKey} />}
      {tab === "blocked" && <BlockedEmails />}
      {composing && (
        <AnnouncementModal
          onSent={() => {
            setSentKey((key) => key + 1);
            loadUsage();
          }}
          onClose={() => setComposing(false)}
        />
      )}
    </div>
  );
}
