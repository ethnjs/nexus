import Link from "next/link";
import { Fragment, type ReactNode } from "react";
import styles from "@/components/profile/Profile.module.css";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { IconDiscord, IconEdit } from "@/components/ui/Icons";
import { formatPhone } from "@/lib/auth";

interface ProfileHeaderUser {
  first_name?: string | null;
  last_name?: string | null;
  // Null for a guest entered without one.
  email: string | null;
  phone: string | null;
  pronouns?: string | null;
  discord_username?: string | null;
}

interface ProfileHeaderProps {
  user: ProfileHeaderUser;
  showEditButton?: boolean;
  // Slots rather than fields on `user`, because this header is also shown to people who
  // shouldn't see account state.
  /** Set below the contact line. */
  badges?: ReactNode;
  /** Set right after the email. */
  emailExtra?: ReactNode;
}

export function ProfileHeader({
  user,
  showEditButton = false,
  badges,
  emailExtra,
}: ProfileHeaderProps) {
  const fullName =
    user.first_name && user.last_name ? `${user.first_name} ${user.last_name}` : (user.email ?? "");
  const contact: { key: string; node: ReactNode }[] = [];
  if (user.email)
    contact.push({
      key: "email",
      node: (
        <span
          className={styles.contactItem}
          style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}
        >
          {user.email}
          {emailExtra}
        </span>
      ),
    });
  if (user.phone)
    contact.push({
      key: "phone",
      node: <span className={styles.contactItem}>{formatPhone(user.phone)}</span>,
    });
  if (user.discord_username)
    contact.push({
      key: "discord",
      node: (
        <span
          className={styles.contactItem}
          style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}
          title="Discord"
        >
          <IconDiscord size={14} />@{user.discord_username}
        </span>
      ),
    });

  return (
    <div className={styles.header}>
      {/* Flat grid children, not a nested text column: on mobile the name
          stays beside the avatar while contact and badges span their own
          rows, which nesting them would make impossible. */}
      <div className={styles.headerRow}>
        <div className={styles.avatar}>
          <AvatarCircle user={user} size={96} />
        </div>

        <div className={styles.nameBlock}>
          <div className={styles.name}>{fullName}</div>
          {user.pronouns && <div className={styles.pronouns}>{user.pronouns}</div>}
        </div>

        <div className={styles.contact}>
          {contact.map((item, i) => (
            <Fragment key={item.key}>
              {i > 0 && <span className={styles.divider} />}
              {item.node}
            </Fragment>
          ))}
        </div>

        {badges && <div className={styles.badges}>{badges}</div>}

        {showEditButton && (
          <Link href="/settings/account" title="Edit account settings" className={styles.editLink}>
            <IconEdit size={13} />
          </Link>
        )}
      </div>
    </div>
  );
}
