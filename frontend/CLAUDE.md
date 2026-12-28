# Frontend

Run from `frontend/`. Before pushing, run `pnpm check`, `pnpm lint:react` and `pnpm typecheck` (CI runs these; the pre-commit hook runs only Biome).

Suppress a Biome rule with `// biome-ignore lint/<group>/<rule>: <reason>`; inside JSX children that has to be `{/* biome-ignore … */}`, since `//` there renders as text. Prefer fixing React Compiler findings to suppressing them: an `eslint-disable` for a `react-hooks` rule makes the compiler rules skip the whole component.

There's no test suite. UI changes are verified by using them in a browser against the local backend, so say so when you haven't. Judge performance on a production build (`pnpm build && pnpm start -p 3001`), not `next dev`.

## Talking to the backend

- `lib/api.ts` is the only API client. Its types mirror the backend's Pydantic response schemas, and endpoints are grouped into `*Api` objects (`tournamentsApi`, `formsApi`, …). A new backend route or response field means updating this file. Don't call `fetch()` elsewhere.
- Errors throw `ApiError` (`.status`, `.detail`); branch on `instanceof ApiError`.
- Requests go to `/api/proxy` (`app/api/proxy/[...path]/route.ts`), which adds the trailing slash, attaches `X-API-Key` on the server, and forwards to the backend. Set `API_URL` in `.env.local` to target a backend on another port or URL. Don't set `NEXT_PUBLIC_API_URL`. Read env vars with `||`, not `??`, so a blank one counts as unset, as in the backend.
- `proxy.ts` is Next.js middleware, not part of the API path. It sends visitors without an `access_token` cookie from the pages that need sign-in to `/`. `isProtectedPath` (`lib/auth.ts`) is the only list of those pages, so add a new signed-in section there. `AuthProvider` (`lib/useAuth.tsx`) rechecks the session on every page change and sends the same pages to `/` once it has ended. Don't redirect on a 401 anywhere else: a request that fails while a page is open should show its error, so unsaved input isn't lost.

## UI kit (`components/ui/`)

- Build with the kit instead of raw HTML controls. Check the folder before writing a new primitive.
- Prop names are shared across the kit: `variant` for color scheme, `locked` for the app's read-only state (native `disabled` only where there's no separate locked concept), and `size` with the same heights everywhere (`xs` 26px, `sm` 28px, `md` 36px, `lg` 48px). New components follow the same names.
- Icons live in `Icons.tsx`; don't inline SVGs.

## Styling

- Components mostly use inline `style={{}}` objects with CSS variable tokens (`var(--color-accent)`) defined in the `@theme` block of `app/globals.css`. Add a `.module.css` file only for what inline styles can't express: hover and focus states, keyframes, media queries. Tailwind utilities appear in a few layout spots; match the file you're editing and don't convert components between styles.
- Use tokens, not hex values.
- Never use a middle dot (`·`) as a separator in UI text. Separate items with spacing, a line break, or punctuation instead.
- `--color-accent` is near-black. Don't use it for hover, drag-over or highlight borders; use `--color-border-strong` with an `--color-accent-subtle` fill.
- Fonts: serif (Georgia) for titles, sans (Geist) for UI, mono (Geist Mono) for data and inputs.

## State

Shared state is React Context through `useX` hook + `XProvider` pairs in `lib/` (`useAuth`, `useTournament`, `useMyMembership`, …). There's no Redux, Zustand or react-query.

## Shift times

Shift times are shown and entered in the tournament's timezone, not the viewer's. Pass `useTournament().timeZone` (or a form's `tournament_timezone`) to the `lib/timeFormat` helpers (`toDateInput`, `toTimeInput`, `fromDayAndTime`, `formatTime`, `formatTimeRange`, `todayIn`), and never read shift times with `Date` getters or `toLocale*`. Wherever shift times appear, show `zoneHint`, which is null when the viewer's clock already matches.
