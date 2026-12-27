"use client";

import { SentEmails } from "@/components/admin/SentEmails";
import { PageHeader } from "@/components/ui/PageHeader";

export default function AdminEmailsPage() {
  return (
    <div>
      <PageHeader heading="Emails" />
      <SentEmails />
    </div>
  );
}
