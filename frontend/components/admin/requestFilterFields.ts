import { seasonsOf, tournamentFilterFields } from "@/components/tournament/tournamentFilterFields";
import type { AdminTournamentRequest, FilterOptionItem, UserSlim } from "@/lib/api";
import { toLocalDateString } from "@/lib/date";
import type { FilterField } from "@/lib/filters/model";
import { userName } from "@/lib/personDisplay";

const TOURNAMENT_FIELDS = ["season", "level", "state"];

function personField(
  key: string,
  label: string,
  section: string,
  requests: AdminTournamentRequest[],
  personOf: (request: AdminTournamentRequest) => UserSlim | null,
): FilterField<AdminTournamentRequest> {
  const options = new Map<number, FilterOptionItem>();
  for (const request of requests) {
    const user = personOf(request);
    if (user) options.set(user.id, { value: String(user.id), label: userName(user) });
  }
  return {
    key,
    label,
    section,
    ops: ["any_of", "none_of"],
    control: "chips",
    searchable: true,
    options: [...options.values()].sort((a, b) => a.label.localeCompare(b.label)),
    rowValues: (request) => {
      const user = personOf(request);
      return user ? [String(user.id)] : [];
    },
  };
}

function dateField(
  key: string,
  label: string,
  dateOf: (request: AdminTournamentRequest) => string | null,
): FilterField<AdminTournamentRequest> {
  return {
    key,
    label,
    section: "Request",
    kind: "date",
    ops: ["within_last", "after", "before"],
    rowValues: (request) => {
      const at = dateOf(request);
      return at ? [toLocalDateString(new Date(at))] : [];
    },
  };
}

/** The Requests tab's filter fields, matched in the browser. */
export function requestFilterFields(
  requests: AdminTournamentRequest[],
): FilterField<AdminTournamentRequest>[] {
  const tournamentFields = tournamentFilterFields(seasonsOf(requests.map((r) => r.tournament)));
  return [
    {
      key: "kind",
      label: "Type",
      section: "Request",
      ops: ["any_of"],
      single: true,
      control: "buttons",
      options: [
        { value: "verification", label: "Verification" },
        { value: "email_limit", label: "Email limit" },
      ],
      rowValues: (request) => [request.kind],
    },
    personField("requested_by", "Requested by", "Request", requests, (r) => r.requested_by),
    dateField("requested", "Requested on", (r) => r.created_at),
    personField("reviewed_by", "Reviewed by", "Request", requests, (r) => r.reviewed_by),
    dateField("reviewed", "Reviewed on", (r) => r.reviewed_at),
    personField("owner", "Owner", "Tournament", requests, (r) => r.tournament.owner),
    ...tournamentFields
      .filter((field) => TOURNAMENT_FIELDS.includes(field.key))
      .map((field) => ({
        ...field,
        section: "Tournament",
        rowValues: (request: AdminTournamentRequest, group: string | null) =>
          field.rowValues?.(request.tournament, group) ?? [],
      })),
  ];
}
