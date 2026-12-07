"use client";

import type { CSSProperties, ReactNode } from "react";
import { DiscordServerBadge } from "@/components/tournament/members/DiscordServerBadge";
import { JoinMethodCell } from "@/components/tournament/members/JoinMethodCell";
import { LongTextCell } from "@/components/tournament/members/LongTextCell";
import { OnboardingProgress } from "@/components/tournament/members/OnboardingProgress";
import { AgeFlagsBadges } from "@/components/tournament/members/sections/AgeFlagsBadges";
import { PreferenceOptionLine } from "@/components/tournament/members/sections/EventPreferencesSection";
import { Badge } from "@/components/ui/Badge";
import { Tooltip } from "@/components/ui/Tooltip";
import type { DisplayConfigCatalogItem, MembershipFull } from "@/lib/api";
import { formatPhone } from "@/lib/auth";
import { eventNameWithDivision } from "@/lib/eventDisplay";
import {
  AVAILABILITY_TRACK_PREFIX,
  DISCORD_SERVER_PREFIX,
  EVENT_PREF_PREFIX,
  FIELD_KEY_PREFIX,
  LUNCH_PREFIX,
  TRACK_PREFIX,
} from "@/lib/memberColumnKeys";
import type { MemberSortField } from "@/lib/memberSort";
import { userAffiliation, userYearLevel } from "@/lib/personDisplay";
import { unslug } from "@/lib/textFormat";
import { formatDateTime, formatDuration } from "@/lib/timeFormat";

// Re-exported so existing importers keep working; the definitions live in lib.
export {
  AVAILABILITY_TRACK_PREFIX,
  DISCORD_SERVER_PREFIX,
  EVENT_PREF_PREFIX,
  FIELD_KEY_PREFIX,
  LUNCH_PREFIX,
  TRACK_PREFIX,
};

// Grid track per kind of data, not per individual column. Width is a property
// of what the cell holds — every track badge is about as wide as every other
// one — so a tournament adding a track never requires a new width decision.
//
// Fixed px wherever the content has a known maximum (a formatted phone, a
// duration like "3mo", a badge); minmax() only where content is genuinely
// open-ended. The min half of each minmax is what stops a narrow window from
// squeezing a cell until it wraps — an `fr` track alone happily shrinks to
// nothing, which is what had phone wrapping.
const WIDTHS = {
  // Never narrower than the longest name with its avatar and Invited badge, like email.
  name: "minmax(max-content, 1.1fr)",
  // Free-text columns are never narrower than their longest value: nothing is
  // cut off, and the table scrolls sideways instead (see Table.module.css's
  // .scroll). Low flex on email, since the spare width is better spent on Roles.
  email: "minmax(max-content, 0.7fr)",
  // Fixed, and sized to the widest formatted number (~95px at 13px sans). It
  // must never shrink: a phone number has no useful truncation.
  phone: "108px",
  discord: "minmax(max-content, 0.6fr)",
  duration: "74px",
  // Wider than `duration` only because "ACCOUNT AGE" is the long header; the
  // value inside is the same "3mo" the other duration columns hold.
  accountAge: "96px",
  method: "100px",
  age: "124px",
  shirtSize: "64px",
  affiliation: "minmax(max-content, 1fr)",
  // "Not a student", the widest value.
  yearLevel: "112px",
  // A 16px ring, a gap and "10/10" — the widest count a real sequence reaches.
  onboarding: "96px",
  track: "104px",
  availabilityDay: "minmax(110px, 0.7fr)",
  lunchCategory: "minmax(max-content, 0.8fr)",
  customField: "minmax(max-content, 1fr)",
  // Paragraph answers wrap to three lines instead of setting the column's width.
  longText: "minmax(200px, 320px)",
  // Free text ("Peanut allergy, vegetarian") — open-ended, read left to right.
  dietary: "minmax(max-content, 1fr)",
  // Never narrower than its longest line: the list is shown whole, and the
  // table scrolls sideways instead of cutting a choice off (see table.scroll).
  eventPrefs: "minmax(max-content, 1fr)",
  // A floor that holds a few chips before they wrap. It no longer gives way
  // as data columns are added — those scroll sideways instead.
  roles: "minmax(240px, 2.6fr)",
  // One icon button (delete) — the header stays blank, "Actions" wouldn't fit.
  actions: "40px",
} as const;

// Applied to every text cell. minWidth:0 is the load-bearing part: a grid
// item defaults to min-width:auto, so it refuses to shrink below its content
// and pushes the row wide instead of ellipsing.
const LEFT_TEXT_CELL: CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  minWidth: 0,
  textAlign: "left",
  display: "block",
  width: "100%",
};

const TEXT_CELL: CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  minWidth: 0,
  // Every configured column centers — header and cell alike — so a row reads
  // as a set of aligned marks rather than ragged text of varying length.
  textAlign: "center",
  display: "block",
  width: "100%",
};

export interface MemberColumn {
  key: string;
  label: string;
  /** Grid track for this column, from the WIDTHS table above. */
  width: string;
  /** Columns centre by default; "start" is for values read left-to-right at length, where a centred ellipsis reads badly. */
  align?: "start";
  render: (membership: MembershipFull) => ReactNode;
  /** Set when the header sorts by this column (see SortableHeader). */
  sortField?: MemberSortField;
}

// The coarse duration ("3mo") with the exact moment behind it on hover —
// the coarse form is what fits the column, but the precise date is what a
// coordinator actually needs when it matters.
function DurationCell({ iso }: { iso: string }) {
  return (
    <span style={{ justifySelf: "center" }}>
      <Tooltip variant="info" message={formatDateTime(iso)} showIcon={false}>
        <span style={{ ...TEXT_CELL, cursor: "default" }}>{formatDuration(iso)}</span>
      </Tooltip>
    </span>
  );
}

function Dash() {
  return <span style={TEXT_CELL}>—</span>;
}

// The columns that exist for every tournament, whatever data it holds.
function fixedColumn(
  key: string,
  collectIsOver18: boolean,
  collectIsOver21: boolean,
): MemberColumn | null {
  switch (key) {
    case "email":
      return {
        key,
        label: "Email",
        width: WIDTHS.email,
        align: "start",
        render: (m) => (
          <span style={LEFT_TEXT_CELL} title={m.user.email ?? undefined}>
            {m.user.email}
          </span>
        ),
      };
    case "phone":
      return {
        key,
        label: "Phone",
        width: WIDTHS.phone,
        render: (m) => (
          <span style={TEXT_CELL}>{m.user.phone ? formatPhone(m.user.phone) : "—"}</span>
        ),
      };
    case "discord":
      return {
        key,
        label: "Discord",
        width: WIDTHS.discord,
        align: "start",
        render: (m) =>
          m.user.discord_username ? (
            <span style={LEFT_TEXT_CELL} title={`@${m.user.discord_username}`}>
              @{m.user.discord_username}
            </span>
          ) : (
            <Dash />
          ),
      };
    case "account_age":
      return {
        key,
        label: "Account Age",
        width: WIDTHS.accountAge,
        sortField: "account_age",
        render: (m) => <DurationCell iso={m.user.created_at} />,
      };
    case "joined":
      return {
        key,
        label: "Joined",
        width: WIDTHS.duration,
        sortField: "joined",
        render: (m) => <DurationCell iso={m.created_at} />,
      };
    case "method":
      return {
        key,
        label: "Method",
        width: WIDTHS.method,
        render: (m) => <JoinMethodCell membership={m} style={{ justifySelf: "center" }} />,
      };
    case "age":
      return {
        key,
        label: "Age",
        width: WIDTHS.age,
        render: (m) => (
          <AgeFlagsBadges
            isOver18={m.is_over_18}
            isOver21={m.is_over_21}
            collectIsOver18={collectIsOver18}
            collectIsOver21={collectIsOver21}
            compact
          />
        ),
      };
    case "shirt_size":
      return {
        key,
        label: "Shirt",
        width: WIDTHS.shirtSize,
        render: (m) => <span style={TEXT_CELL}>{m.user.shirt_size ?? "—"}</span>,
      };
    case "affiliation":
      return {
        key,
        label: "Affiliation",
        width: WIDTHS.affiliation,
        sortField: "affiliation",
        render: (m) => {
          const text = userAffiliation(m.user, true);
          return text ? (
            <span style={TEXT_CELL} title={userAffiliation(m.user) ?? undefined}>
              {text}
            </span>
          ) : (
            <Dash />
          );
        },
      };
    case "year_level":
      return {
        key,
        label: "Year Level",
        width: WIDTHS.yearLevel,
        sortField: "year_level",
        render: (m) => <span style={TEXT_CELL}>{userYearLevel(m.user) ?? "—"}</span>,
      };
    case "dietary_restriction":
      return {
        key,
        label: "Dietary",
        width: WIDTHS.dietary,
        align: "start",
        render: (m) => {
          const text = m.user.dietary_restriction;
          return text ? (
            <span style={LEFT_TEXT_CELL} title={text}>
              {text}
            </span>
          ) : (
            <Dash />
          );
        },
      };
    case "onboarding":
      return {
        key,
        label: "Onboarding",
        width: WIDTHS.onboarding,
        render: (m) => (
          <span style={{ display: "flex", justifyContent: "center", minWidth: 0 }}>
            <OnboardingProgress progress={m.onboarding} />
          </span>
        ),
      };
    default:
      return null;
  }
}

// Same option-snapshot unwrapping the panel's Custom Responses does — a
// select answer is stored as {option_id, value, label}, not a bare string.
export function formatAnswer(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.map(formatAnswer).join(", ") : "—";
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    if ("option_id" in record) return String(record.value ?? record.label ?? "");
    return Object.values(record).map(formatAnswer).join(", ");
  }
  return String(value);
}

// One column per entity — a track, an availability day, a lunch category, a
// track's event preferences, a custom field. The label comes from the
// display-config catalog, which named the key in the first place, so the two
// can't disagree. Per-track kinds suffix it ("Day 1 status"), since status,
// availability and preferences would otherwise all be headed "Day 1".
// "lunch:{track_id}:{category}" — a category is a slug, so it can never
// contain a colon of its own; splitting on the first separator is safe.
function splitLunchKey(key: string): [number, string] {
  const rest = key.slice(LUNCH_PREFIX.length);
  const separator = rest.indexOf(":");
  return separator === -1
    ? [Number(rest), ""]
    : [Number(rest.slice(0, separator)), rest.slice(separator + 1)];
}

/** A per-track column's header with one track, whose name is the tournament's;
 *  null for a key that isn't per track. */
export function soleTrackColumnLabel(key: string): string | null {
  if (key.startsWith(TRACK_PREFIX)) return "Status";
  if (key.startsWith(AVAILABILITY_TRACK_PREFIX)) return "Availability";
  if (key.startsWith(DISCORD_SERVER_PREFIX)) return "Discord server";
  if (key.startsWith(EVENT_PREF_PREFIX)) return "Event prefs";
  if (key.startsWith(LUNCH_PREFIX)) return unslug(splitLunchKey(key)[1]);
  return null;
}

function entityColumn(
  key: string,
  label: string,
  simple: boolean,
  questionTypes: string[] = [],
): MemberColumn | null {
  const sole = simple ? soleTrackColumnLabel(key) : null;
  if (key.startsWith(TRACK_PREFIX)) {
    const trackId = Number(key.slice(TRACK_PREFIX.length));
    return {
      key,
      label: sole ?? `${label} status`,
      width: WIDTHS.track,
      sortField: key,
      render: (m) => {
        const status = (m.track_statuses ?? []).find((t) => t.track_id === trackId);
        if (!status) return <Dash />;
        return (
          <Badge variant={status.status === "pending" ? "pending" : status.status}>
            {status.status}
          </Badge>
        );
      },
    };
  }
  if (key.startsWith(DISCORD_SERVER_PREFIX)) {
    const trackId = Number(key.slice(DISCORD_SERVER_PREFIX.length));
    return {
      key,
      label: sole ?? `${label} Discord`,
      width: WIDTHS.track,
      render: (m) => {
        const server = (m.discord_servers ?? []).find((s) => s.track_id === trackId);
        return server ? <DiscordServerBadge state={server.state} /> : <Dash />;
      },
    };
  }
  if (key.startsWith(AVAILABILITY_TRACK_PREFIX)) {
    const trackId = Number(key.slice(AVAILABILITY_TRACK_PREFIX.length));
    return {
      key,
      label: sole ?? `${label} availability`,
      width: WIDTHS.availabilityDay,
      sortField: key,
      render: (m) => {
        // Keyed by track, not by day: two sites running the same Saturday are
        // separate tracks, and pooling their shifts into one column would
        // claim a member is free at both.
        const shifts = (m.availability ?? []).filter((shift) => shift.track_id === trackId);
        if (shifts.length === 0) return <Dash />;
        return (
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: "4px",
              minWidth: 0,
              justifyContent: "center",
            }}
          >
            {shifts.map((shift) => (
              <Badge key={shift.shift_id} variant="confirmed">
                {shift.label}
              </Badge>
            ))}
          </div>
        );
      },
    };
  }
  if (key.startsWith(LUNCH_PREFIX)) {
    const [trackId, category] = splitLunchKey(key);
    return {
      key,
      label: sole ?? label,
      width: WIDTHS.lunchCategory,
      sortField: key,
      render: (m) => {
        // Both halves: Day 1's protein and Day 2's protein are different
        // questions, and the category alone would merge them.
        const picks = (m.lunch ?? []).filter(
          (row) => row.track_id === trackId && row.category === category,
        );
        if (picks.length === 0) return <Dash />;
        const text = picks.map((p) => p.value).join(", ");
        return (
          <span style={TEXT_CELL} title={text}>
            {text}
          </span>
        );
      },
    };
  }
  if (key.startsWith(EVENT_PREF_PREFIX)) {
    const trackId = Number(key.slice(EVENT_PREF_PREFIX.length));
    return {
      key,
      label: sole ?? `${label} prefs`,
      width: WIDTHS.eventPrefs,
      align: "start",
      render: (m) => {
        const answer = (m.event_preferences ?? []).find((p) => p.track_id === trackId);
        if (!answer || answer.options.length === 0) return <Dash />;
        // Rank order; an unranked pick (a checkbox question) keeps its place after the ranked ones.
        const options = [...answer.options].sort(
          (a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity),
        );
        // One choice per line, as in the panel. A grouped option can't open
        // here, so its events are on hover instead.
        return (
          <div style={{ display: "flex", flexDirection: "column", gap: "4px", padding: "2px 0" }}>
            {options.map((option, i) => (
              <div
                key={option.option_id ?? `orphan-${i}`}
                style={{ display: "flex", alignItems: "center", gap: "6px", whiteSpace: "nowrap" }}
                title={
                  option.events.length > 1
                    ? option.events.map(eventNameWithDivision).join("\n")
                    : undefined
                }
              >
                <PreferenceOptionLine option={option} compact />
              </div>
            ))}
          </div>
        );
      },
    };
  }
  if (key.startsWith(FIELD_KEY_PREFIX)) {
    const longText = questionTypes.includes("long_text");
    return {
      key,
      label,
      width: longText ? WIDTHS.longText : WIDTHS.customField,
      align: longText ? "start" : undefined,
      render: (m) => {
        const answer = (m.custom_responses ?? []).find(
          (a) => `${FIELD_KEY_PREFIX}${a.field_key}` === key,
        );
        const text = answer ? formatAnswer(answer.value) : "—";
        if (longText)
          return answer ? <LongTextCell text={text} /> : <span style={LEFT_TEXT_CELL}>—</span>;
        return (
          <span style={TEXT_CELL} title={text}>
            {text}
          </span>
        );
      },
    };
  }
  return null;
}

/**
 * Resolves saved column keys into renderable columns, dropping any that no
 * longer resolve — a deleted track's key outlives the track, and a stale key
 * must not blank out the whole table. Labels come from the display-config
 * catalog; the fallback only matters if the catalog hasn't loaded yet.
 */
export function resolveColumns(
  keys: string[],
  catalog: Map<string, DisplayConfigCatalogItem>,
  collectIsOver18: boolean,
  collectIsOver21: boolean,
  simple: boolean,
): MemberColumn[] {
  return keys
    .map(
      (key) =>
        fixedColumn(key, collectIsOver18, collectIsOver21) ??
        entityColumn(
          key,
          catalog.get(key)?.label ?? unslug(key.split(":").pop() ?? key),
          simple,
          catalog.get(key)?.question_types,
        ),
    )
    .filter((column): column is MemberColumn => column !== null);
}

export const COLUMN_WIDTHS = WIDTHS;
