// Formatters built once and reused: toLocale*String with an options object
// constructs a fresh Intl.DateTimeFormat on every call, which is slow enough
// to dominate a render that formats a few hundred times (the assignments board).
const DATE_FMT = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
});
const DAY_LABEL_FMT = new Intl.DateTimeFormat("en-US", {
  weekday: "short",
  month: "short",
  day: "numeric",
});
const DATE_TIME_FMT = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
});

// Per-zone formatters, cached for the same reason as the ones above.
const zoneFormats = new Map<string, Intl.DateTimeFormat>();
function zoneFormat(timeZone: string, kind: "parts" | "time" | "zone"): Intl.DateTimeFormat {
  const key = `${kind}|${timeZone}`;
  let format = zoneFormats.get(key);
  if (!format) {
    format = new Intl.DateTimeFormat(
      "en-US",
      kind === "parts"
        ? {
            timeZone,
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
            hourCycle: "h23",
          }
        : kind === "time"
          ? { timeZone, hour: "numeric", minute: "2-digit" }
          : { timeZone, timeZoneName: "short" },
    );
    zoneFormats.set(key, format);
  }
  return format;
}

// ISO strings are the backend's shift times, re-read on every render of the
// assignments board; formatToParts is too slow to repeat for each.
const wallClocks = new Map<string, { day: string; time: string }>();

// An instant's wall clock in `timeZone`: its day ("YYYY-MM-DD") and time ("HH:mm").
function wallClock(instant: string | number, timeZone: string): { day: string; time: string } {
  const key = typeof instant === "string" ? `${timeZone}|${instant}` : null;
  const cached = key && wallClocks.get(key);
  if (cached) return cached;
  const p: Record<string, string> = {};
  for (const part of zoneFormat(timeZone, "parts").formatToParts(new Date(instant))) {
    p[part.type] = part.value;
  }
  const clock = { day: `${p.year}-${p.month}-${p.day}`, time: `${p.hour}:${p.minute}` };
  if (key) wallClocks.set(key, clock);
  return clock;
}

export function formatDate(iso: string): string {
  return DATE_FMT.format(new Date(iso));
}

// An ISO datetime's day ("YYYY-MM-DD") and time of day ("HH:mm") in
// `timeZone`, the values the date and time pickers hold, and back again with
// fromDayAndTime. Shift times always go through the tournament's timezone,
// never the viewer's.
export function toDateInput(iso: string | null, timeZone: string): string {
  return iso ? wallClock(iso, timeZone).day : "";
}

// Today's date ("YYYY-MM-DD") in `timeZone`. A number skips wallClock's cache.
export function todayIn(timeZone: string): string {
  return wallClock(Date.now(), timeZone).day;
}

export function toTimeInput(iso: string | null, timeZone: string): string {
  return iso ? wallClock(iso, timeZone).time : "";
}

// The offset is looked up for that day, so DST is right whatever today is. In
// zones behind UTC (every offered zone that observes DST), a time skipped by
// spring-forward lands an hour later and a repeated fall-back time takes its
// first occurrence.
export function fromDayAndTime(day: string, time: string, timeZone: string): string | null {
  if (!day || !time) return null;
  const asUtc = Date.parse(`${day}T${time}:00Z`);
  const offsetAt = (t: number) => {
    const w = wallClock(t, timeZone);
    return Date.parse(`${w.day}T${w.time}:00Z`) - t;
  };
  const first = asUtc - offsetAt(asUtc);
  const second = asUtc - offsetAt(first);
  const exact = wallClock(second, timeZone);
  return new Date(exact.day === day && exact.time === time ? second : first).toISOString();
}

// The viewer's own timezone, for comparing against a tournament's.
export function deviceTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone;
}

// "Times are in PDT." when the viewer's device keeps a different clock than
// `timeZone` on `day` (YYYY-MM-DD, default today), else null.
export function zoneHint(timeZone: string, day?: string): string | null {
  const at = day ? `${day}T12:00:00Z` : Date.now();
  const here = wallClock(at, deviceTimeZone());
  const there = wallClock(at, timeZone);
  if (here.day === there.day && here.time === there.time) return null;
  return `Times are in ${zoneLabel(timeZone, at)}.`;
}

// "PDT" — `timeZone`'s short name at `iso`, which picks daylight vs standard.
export function zoneLabel(timeZone: string, iso: string | number): string {
  const parts = zoneFormat(timeZone, "zone").formatToParts(new Date(iso));
  return parts.find((p) => p.type === "timeZoneName")?.value ?? timeZone;
}

// A bare "HH:mm" with no date attached as "2:30 PM".
export function formatTimeOfDay(hhmm: string): string {
  if (!hhmm) return "";
  const [h, m] = hhmm.split(":").map(Number);
  const period = h < 12 ? "AM" : "PM";
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${String(m).padStart(2, "0")} ${period}`;
}

// Loosely typed time → "HH:mm", or null if it can't be read. Takes "930",
// "9:30a", "14:15", "2pm". An hour of 1–11 with no am/pm keeps `current`'s
// half of the day ("230" on a 2:00 PM cell is 2:30 PM); a bare 12 is noon.
export function parseLooseTime(text: string, current: string): string | null {
  const t = text.trim().toLowerCase().replace(/\s+/g, "").replace(/\./g, "");
  const m = /^(\d{1,2}):(\d{2})([ap]m?)?$/.exec(t) ?? /^(\d{1,4})([ap]m?)?$/.exec(t);
  if (!m) return null;
  let hour: number;
  let minute: number;
  let suffix: string | undefined;
  if (m.length === 4) {
    hour = Number(m[1]);
    minute = Number(m[2]);
    suffix = m[3];
  } else {
    // Bare digits: the last two are minutes once there are more than two.
    const digits = m[1];
    hour = Number(digits.length > 2 ? digits.slice(0, -2) : digits);
    minute = digits.length > 2 ? Number(digits.slice(-2)) : 0;
    suffix = m[2];
  }
  if (minute > 59) return null;
  if (suffix) {
    if (hour < 1 || hour > 12) return null;
    hour = suffix.startsWith("p") ? (hour % 12) + 12 : hour % 12;
  } else {
    if (hour > 23) return null;
    const currentIsPm = Number(current.split(":")[0]) >= 12;
    if (hour >= 1 && hour <= 11 && currentIsPm) hour += 12;
  }
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

// "Wed, Mar 14" — weekday alongside the date so same-named shifts/events on
// different days of a multi-day tournament aren't ambiguous in a picker.
export function formatDayLabel(dayISO: string): string {
  return DAY_LABEL_FMT.format(new Date(`${dayISO}T00:00:00`));
}

// Date + time, for a tooltip pinning down the exact moment behind a coarse
// label like formatDuration's "3d" or "Today".
export function formatDateTime(iso: string): string {
  return DATE_TIME_FMT.format(new Date(iso));
}

// Time only, no date — for compact display where the date is already
// established by context (e.g. a shift chip inside an event whose own
// start/end date is already shown above it).
export function formatTime(iso: string, timeZone: string): string {
  return zoneFormat(timeZone, "time").format(new Date(iso));
}

export function parseUserAgent(ua: string | null): string {
  if (!ua) return "Unknown device";

  let os = "Unknown OS";
  if (/Windows/.test(ua)) os = "Windows";
  else if (/Mac OS X|Macintosh/.test(ua)) os = "macOS";
  else if (/Android/.test(ua)) os = "Android";
  else if (/iPhone|iPad|iPod/.test(ua)) os = "iOS";
  else if (/Linux/.test(ua)) os = "Linux";

  let browser = "Unknown browser";
  if (/Edg\//.test(ua)) browser = "Edge";
  else if (/OPR\//.test(ua)) browser = "Opera";
  else if (/Chrome\//.test(ua)) browser = "Chrome";
  else if (/Firefox\//.test(ua)) browser = "Firefox";
  else if (/Safari\//.test(ua)) browser = "Safari";

  return `${browser} on ${os}`;
}

export function formatRelativeTime(iso: string | null): string {
  if (!iso) return "Unknown";

  const diffSec = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (diffSec < 60) return "Just now";

  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;

  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;

  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}d ago`;
}

// Coarser than formatRelativeTime — days/weeks/months/years once at least a
// day old, minutes/hours within the first day (no bare "Today" — "3h"/"12m"
// is more useful at a glance). For durations where "3mo" reads better than
// a precise-to-the-minute figure past the first day (account age,
// membership tenure).
export function formatDuration(iso: string): string {
  const ms = Date.now() - new Date(iso).getTime();
  const days = Math.floor(ms / 86400000);
  if (days < 1) {
    const hours = Math.floor(ms / 3600000);
    if (hours < 1) return `${Math.max(1, Math.floor(ms / 60000))}m`;
    return `${hours}h`;
  }
  if (days < 7) return `${days}d`;
  if (days < 30) return `${Math.floor(days / 7)}w`;
  if (days < 365) return `${Math.floor(days / 30)}mo`;
  return `${Math.floor(days / 365)}y`;
}

// Counts down to a future point (e.g. an invite's expiry) — "2d 4h 13m 45s".
// Never collapses away smaller units once a larger one is showing.
export function formatCountdown(msRemaining: number): string {
  if (msRemaining <= 0) return "Expired";
  const totalSeconds = Math.floor(msRemaining / 1000);
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;

  const parts: string[] = [];
  if (days > 0) parts.push(`${days}d`);
  if (days > 0 || hours > 0) parts.push(`${hours}h`);
  if (days > 0 || hours > 0 || minutes > 0) parts.push(`${minutes}m`);
  parts.push(`${seconds}s`);
  return parts.join(" ");
}

// The clock times several windows cover together, earliest start to latest
// end: "7:00 AM–5:00 PM". ISO strings from the backend share one format and
// timezone, so they compare as strings in time order.
export function formatTimeRange(
  windows: { start: string; end: string }[],
  timeZone: string,
): string {
  const start = windows.reduce((min, w) => (w.start < min ? w.start : min), windows[0].start);
  const end = windows.reduce((max, w) => (w.end > max ? w.end : max), windows[0].end);
  return `${formatTime(start, timeZone)}–${formatTime(end, timeZone)}`;
}

// How long a start→end window lasts: "45m", "2h", "1h 30m". Not
// formatDuration, which is how long *ago* something was.
export function formatSpan(startIso: string, endIso: string): string {
  const minutes = Math.max(
    0,
    Math.round((new Date(endIso).getTime() - new Date(startIso).getTime()) / 60000),
  );
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h === 0) return `${m}m`;
  return m === 0 ? `${h}h` : `${h}h ${m}m`;
}
