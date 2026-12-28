"use client";

import { useState } from "react";
import { BlockedEmails } from "@/components/admin/BlockedEmails";
import { SentEmails } from "@/components/admin/SentEmails";
import { PageHeader } from "@/components/ui/PageHeader";
import { TabStrip } from "@/components/ui/TabStrip";

type Tab = "sent" | "blocked";

export default function AdminEmailsPage() {
  const [tab, setTab] = useState<Tab>("sent");

  return (
    <div>
      <PageHeader heading="Emails" />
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
