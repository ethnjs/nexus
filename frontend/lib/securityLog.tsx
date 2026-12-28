import { type ComponentType, Fragment, type ReactNode } from "react";
import {
  IconBan,
  IconCheck,
  IconDiscord,
  IconEdit,
  IconKey,
  IconLock,
  IconLogout,
  IconMail,
  IconMinus,
  IconPlus,
  IconRestore,
  IconSwap,
  IconTrash,
  IconUser,
  IconUserShield,
} from "@/components/ui/Icons";
import type { AdminSecurityLogEntry, AdminUserListItem, MySecurityLogEntry } from "@/lib/api";
import { dateField } from "@/lib/auditLogFilters";
import type { AuditLogTone } from "@/lib/auditLogIcons";
import type { FilterField } from "@/lib/filters/model";
import { userName } from "@/lib/personDisplay";

type SecurityLogEntry = MySecurityLogEntry | AdminSecurityLogEntry;
type Extra = Record<string, unknown>;
type Icon = ComponentType<{ size?: number }>;

/** How a sentence names the account's owner. */
export interface OwnerWords {
  /** Whoever acted, starting the sentence. */
  actor: ReactNode;
  /** "your", "their", or a name with 's, after the actor has been named. */
  their: ReactNode;
  /** "you" or a name. Only used when an admin acted. */
  them: ReactNode;
  /** "Your" or a name with 's, in a sentence that doesn't name the actor. */
  Their: ReactNode;
}

interface SecurityAction {
  label: string;
  icon: [Icon, AuditLogTone];
  describe: (extra: Extra, words: OwnerWords, entry: SecurityLogEntry) => ReactNode;
}

function Value({ children }: { children: unknown }) {
  return <strong>{String(children ?? "unknown")}</strong>;
}

function capitalized(value: unknown): string {
  const text = String(value);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const UNDONE: Record<string, (email: ReactNode, w: OwnerWords) => ReactNode> = {
  added: (email) => <>adding {email}</>,
  primary: (email, w) => (
    <>
      making {email} {w.their} primary email
    </>
  ),
  removed: (email) => <>removing {email}</>,
  google_connected: (email) => <>connecting Google ({email})</>,
  google_disconnected: (email) => <>disconnecting Google ({email})</>,
};

/** "a", "a and b", or "a, b, and c". */
function listed(items: ReactNode[]): ReactNode {
  return items.map((item, i) => {
    const last = i === items.length - 1;
    const before = i === 0 ? "" : last ? (items.length > 2 ? ", and " : " and ") : ", ";
    return (
      // biome-ignore lint/suspicious/noArrayIndexKey: an entry's items never change
      <Fragment key={i}>
        {before}
        {item}
      </Fragment>
    );
  });
}

function emailValues(emails: unknown): ReactNode {
  // biome-ignore lint/correctness/useJsxKeyInIterable: listed() keys them
  return listed((emails as string[]).map((email) => <Value>{email}</Value>));
}

function googleValue(email: unknown): ReactNode {
  return email ? (
    <>
      Google (<Value>{email}</Value>)
    </>
  ) : (
    "Google"
  );
}

/** What an undo link changed, as phrases that follow "It". */
function undoChanges(e: Extra, w: OwnerWords): ReactNode[] {
  const changes: ReactNode[] = [];
  if (e.removed) changes.push(<>removed {emailValues(e.removed)}</>);
  if (e.put_back) changes.push(<>added back {emailValues(e.put_back)}</>);
  if (e.primary) {
    changes.push(
      <>
        made <Value>{e.primary}</Value> {w.their} primary email
      </>,
    );
  }
  if ("google_disconnected" in e) {
    changes.push(<>disconnected {googleValue(e.google_disconnected)}</>);
  }
  if ("google_reconnected" in e) {
    changes.push(<>reconnected {googleValue(e.google_reconnected)}</>);
  }
  return changes;
}

// Keyed by the actions in the backend's app/core/security_log.py.
const ACTIONS: Record<string, SecurityAction> = {
  account_created: {
    label: "Account created",
    icon: [IconPlus, "added"],
    describe: (_, w) => (
      <>
        {w.actor} created {w.their} account
      </>
    ),
  },
  session_created: {
    label: "Signed in",
    icon: [IconUser, "neutral"],
    describe: (e, w) => (
      <>
        {w.actor} signed in
        {e.email ? (
          <>
            {" "}
            with <Value>{e.email}</Value>
          </>
        ) : null}
        {e.admin_code ? ", using a one-time code from a NEXUS admin" : null}
      </>
    ),
  },
  other_sessions_revoked: {
    label: "Signed out other sessions",
    icon: [IconLogout, "neutral"],
    describe: (_, w) => (
      <>
        {w.actor} signed out of all {w.their} other sessions
      </>
    ),
  },
  password_set: {
    label: "Password set",
    icon: [IconLock, "added"],
    describe: (_, w) => <>{w.actor} set a password</>,
  },
  password_changed: {
    label: "Password changed",
    icon: [IconLock, "neutral"],
    describe: (_, w) => (
      <>
        {w.actor} changed {w.their} password
      </>
    ),
  },
  password_reset: {
    label: "Password reset",
    icon: [IconLock, "neutral"],
    describe: (_, w) => (
      <>
        {w.actor} reset {w.their} password with an emailed link
      </>
    ),
  },
  email_added: {
    label: "Email added",
    icon: [IconPlus, "added"],
    describe: (e, w) => (
      <>
        {w.actor} added <Value>{e.email}</Value> to {w.their} account
      </>
    ),
  },
  email_verified: {
    label: "Email verified",
    icon: [IconCheck, "added"],
    describe: (e, w) => (
      <>
        {w.actor} verified <Value>{e.email}</Value>
      </>
    ),
  },
  email_replaced: {
    label: "Email replaced",
    icon: [IconSwap, "neutral"],
    describe: (e, w, entry) =>
      entry.by_admin ? (
        <>
          {w.actor} replaced {w.their} email <Value>{e.old}</Value> with <Value>{e.new}</Value>
        </>
      ) : (
        <>
          {w.Their} Google email changed from <Value>{e.old}</Value> to <Value>{e.new}</Value>
        </>
      ),
  },
  email_removed: {
    label: "Email removed",
    icon: [IconMinus, "removed"],
    describe: (e, w) => (
      <>
        {w.actor} removed <Value>{e.email}</Value> from {w.their} account
      </>
    ),
  },
  primary_email_changed: {
    label: "Primary email changed",
    icon: [IconSwap, "neutral"],
    describe: (e, w) => (
      <>
        {w.actor} changed {w.their} primary email from <Value>{e.old}</Value> to{" "}
        <Value>{e.new}</Value>
      </>
    ),
  },
  google_connected: {
    label: "Google connected",
    icon: [IconPlus, "added"],
    describe: (e, w) => (
      <>
        {w.actor} connected Google
        {e.email ? (
          <>
            {" "}
            (<Value>{e.email}</Value>)
          </>
        ) : null}
      </>
    ),
  },
  google_disconnected: {
    label: "Google disconnected",
    icon: [IconMinus, "removed"],
    describe: (e, w) => (
      <>
        {w.actor} disconnected Google
        {e.email ? (
          <>
            {" "}
            (<Value>{e.email}</Value>)
          </>
        ) : null}{" "}
        from {w.their} account
      </>
    ),
  },
  discord_connected: {
    label: "Discord connected",
    icon: [IconDiscord, "added"],
    describe: (e, w) => (
      <>
        {w.actor} connected Discord
        {e.username ? (
          <>
            {" "}
            (<Value>{`@${e.username}`}</Value>)
          </>
        ) : null}
      </>
    ),
  },
  discord_disconnected: {
    label: "Discord disconnected",
    icon: [IconDiscord, "removed"],
    describe: (e, w) => (
      <>
        {w.actor} disconnected Discord
        {e.username ? (
          <>
            {" "}
            (<Value>{`@${e.username}`}</Value>)
          </>
        ) : null}
      </>
    ),
  },
  change_undone: {
    label: "Change undone",
    icon: [IconRestore, "neutral"],
    describe: (e, w) => {
      const changes = undoChanges(e, w);
      return (
        <>
          {w.actor} used an emailed link to undo{" "}
          {UNDONE[String(e.change)]?.(<Value>{e.email}</Value>, w) ?? "a change"}, which also set a
          new password and signed out every session.
          {changes.length > 0 && <> It {listed(changes)}.</>}
          {!e.restored &&
            " Not everything could be restored, because another account now has an email or Google account it would have put back."}
        </>
      );
    },
  },
  account_deactivated: {
    label: "Account deactivated",
    icon: [IconBan, "removed"],
    describe: (_, w) => (
      <>
        {w.actor} deactivated {w.their} account
      </>
    ),
  },
  account_locked: {
    label: "Account locked",
    icon: [IconLock, "removed"],
    describe: (_, w) => <>{w.Their} account was locked for a date of birth under 13</>,
  },
  account_deleted: {
    label: "Account deleted",
    icon: [IconTrash, "removed"],
    describe: (_, w) => (
      <>
        {w.actor} deleted {w.their} account
      </>
    ),
  },
  role_updated: {
    label: "Account role changed",
    icon: [IconUserShield, "neutral"],
    describe: (e, w) => (
      <>
        {w.actor} changed {w.their} role from <Value>{capitalized(e.old)}</Value> to{" "}
        <Value>{capitalized(e.new)}</Value>
      </>
    ),
  },
  status_updated: {
    label: "Account status changed",
    icon: [IconEdit, "neutral"],
    describe: (e, w) => (
      <>
        {w.actor} changed {w.their} account status from <Value>{capitalized(e.old)}</Value> to{" "}
        <Value>{capitalized(e.new)}</Value>
      </>
    ),
  },
  sign_in_code_issued: {
    label: "One-time sign-in code created",
    icon: [IconKey, "neutral"],
    describe: (_, w) => (
      <>
        {w.actor} created a one-time sign-in code for {w.them}
      </>
    ),
  },
  password_reset_sent: {
    label: "Password reset email sent",
    icon: [IconMail, "neutral"],
    describe: (e, w) => (
      <>
        {w.actor} sent {w.them} a password reset email at <Value>{e.email}</Value>
      </>
    ),
  },
  email_unblocked: {
    label: "Email allowed again",
    icon: [IconMail, "added"],
    describe: (e, w) => (
      <>
        {w.actor} allowed NEXUS to email {w.them} at <Value>{e.email}</Value> again
      </>
    ),
  },
};

export function securityActionLabel(action: string): string {
  return ACTIONS[action]?.label ?? action;
}

export function securityActionIcon(action: string): [Icon, AuditLogTone] {
  return ACTIONS[action]?.icon ?? [IconEdit, "neutral"];
}

/** What happened, as a sentence. */
export function describeSecurityEntry(entry: SecurityLogEntry, words: OwnerWords): ReactNode {
  return ACTIONS[entry.action]?.describe(entry.extra_data ?? {}, words, entry) ?? entry.action;
}

/** The admin security log's filter fields. Keys are the backend's ACTIVITY_FILTER_KEYS. */
export function securityLogFilterFields(users: AdminUserListItem[]): FilterField[] {
  return [
    {
      key: "action",
      label: "Action",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: Object.entries(ACTIONS).map(([value, { label }]) => ({ value, label })),
    },
    {
      key: "person",
      label: "Done by",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: users.map((user) => ({ value: String(user.id), label: userName(user) })),
    },
    dateField("Date"),
  ];
}
