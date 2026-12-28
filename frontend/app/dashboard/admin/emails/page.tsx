"use client";

import { useCallback, useEffect, useState } from "react";
import { BlockedEmails } from "@/components/admin/BlockedEmails";
import { SentEmails } from "@/components/admin/SentEmails";
import { EmailUsageBar } from "@/components/tournament/EmailUsageBar";
import { Card } from "@/components/ui/Card";
import { PageHeader } from "@/components/ui/PageHeader";
import { TabStrip } from "@/components/ui/TabStrip";
import { adminEmailsApi, type EmailUsageCount } from "@/lib/api";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

type Tab = "sent" | "blocked";

export default function AdminEmailsPage() {
  const [tab, setTab] = useState<Tab>("sent");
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
      <PageHeader heading="Emails" />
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
          { key: "blocked", label: "Bounces and complaints" },
        ]}
        activeKey={tab}
        onChange={setTab}
      />
      {tab === "sent" ? <SentEmails /> : <BlockedEmails />}
    </div>
  );
}
