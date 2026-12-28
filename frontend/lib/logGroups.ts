const MIN_GROUP_SIZE = 3;
const MAX_GAP_MS = 60_000;

const PAGE_SIZE = 200;
const MIN_NEW_ROWS = 25;
const MAX_REQUESTS = 5;

interface LogEntry {
  id: number;
  created_at: string;
}

interface LogPage<T> {
  items: T[];
  next_before_id: number | null;
}

/**
 * Splits entries, newest first, into a log's rows: one entry each, or several that share a
 * `groupKey` and were made close together. A null key never groups. A group sits where its
 * newest entry was, and other entries between its own don't break it up.
 */
export function groupNearby<T extends LogEntry>(
  entries: T[],
  groupKey: (entry: T) => string | null,
): T[][] {
  const runs: T[][] = [];
  const latestRunByKey = new Map<string, T[]>();
  const runByEntryId = new Map<number, T[]>();

  for (const entry of entries) {
    const key = groupKey(entry);
    let run = key === null ? undefined : latestRunByKey.get(key);
    const previous = run?.at(-1);
    if (
      !run ||
      !previous ||
      Date.parse(previous.created_at) - Date.parse(entry.created_at) > MAX_GAP_MS
    ) {
      run = [];
      runs.push(run);
      if (key !== null) latestRunByKey.set(key, run);
    }
    run.push(entry);
    runByEntryId.set(entry.id, run);
  }

  return entries.flatMap((entry) => {
    const run = runByEntryId.get(entry.id) ?? [entry];
    if (run.length < MIN_GROUP_SIZE) return [[entry]];
    return run[0] === entry ? [run] : [];
  });
}

/** Adds pages after `loaded` until enough new rows show, since a whole page can fall in one group. */
export async function loadMoreRows<T>(
  loaded: LogPage<T>,
  fetchPage: (page: { limit: number; before_id?: number }) => Promise<LogPage<T>>,
  group: (items: T[]) => T[][],
): Promise<LogPage<T>> {
  const targetRows = group(loaded.items).length + MIN_NEW_ROWS;
  let { items, next_before_id } = loaded;
  for (let request = 0; request < MAX_REQUESTS; request++) {
    const page = await fetchPage({ limit: PAGE_SIZE, before_id: next_before_id ?? undefined });
    items = [...items, ...page.items];
    next_before_id = page.next_before_id;
    if (next_before_id === null || group(items).length >= targetRows) break;
  }
  return { items, next_before_id };
}
