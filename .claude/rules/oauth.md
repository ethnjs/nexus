---
paths:
  - "backend/app/api/routes/oauth.py"
  - "backend/app/core/oauth.py"
  - "backend/tests/api/test_oauth_google.py"
  - "backend/app/core/email_codes.py"
  - "frontend/app/(auth)/sign-in/**"
  - "frontend/components/auth/GoogleSignInButton.tsx"
---

# OAuth sign-in

Read `backend/docs/oauth-identities.md` before changing Google sign-in or account linking. Update it in the same PR when behavior changes.

- The Google callback never creates an account or an identity, and creates a session only for a linked Google account while codes are off. Otherwise a linked Google account starts the same `sign_in` code challenge as password sign-in; any other starts a `sign_up` challenge that `/auth/code/verify/` finishes. Either goes to `/sign-in` in the URL fragment, never the query string.
- Create, claim, or link an account only after inbox proof (an emailed code or link), never on a provider's email claim alone, and even while `LOGIN_CODES_REQUIRED` is false.
- When an already signed-in user links Google, a Gmail or Workspace address counts as verified without a code (`google_proves_inbox`). Don't extend that to deciding whose account it is.
- Linking or unlinking a provider depends on `require_recent_code`. A link start is a POST that returns the provider URL as JSON, so the frontend can run it through `useStepUp`; only signed-out Google sign-in starts with a GET redirect.
