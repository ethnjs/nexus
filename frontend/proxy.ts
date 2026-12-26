import { type NextRequest, NextResponse } from "next/server";
import { isProtectedPath, safeRedirectPath } from "@/lib/auth";

const API_URL = process.env.API_URL || "http://localhost:8000";
const API_KEY = process.env.API_KEY || "";

const AUTH_ROUTES = ["/", "/sign-in", "/sign-up"];
const TOKEN_REQUIRED_ROUTES = ["/reset-password", "/confirm-email-change", "/revert-email-change"];

function backendHeaders(request: NextRequest): HeadersInit {
  return {
    ...(API_KEY ? { "X-API-Key": API_KEY } : {}),
    Cookie: request.headers.get("cookie") ?? "",
  };
}

// Only a 401 means the session is gone; a backend outage shouldn't sign anyone out.
async function sessionIsDead(request: NextRequest): Promise<boolean> {
  try {
    const res = await fetch(`${API_URL}/users/me/`, { headers: backendHeaders(request) });
    return res.status === 401;
  } catch {
    return false;
  }
}

// The backend owns the cookie's domain and flags, so its logout response does the clearing.
async function clearSessionCookie(request: NextRequest, response: NextResponse) {
  const res = await fetch(`${API_URL}/auth/logout/`, {
    method: "POST",
    headers: backendHeaders(request),
  }).catch(() => null);
  for (const cookie of res?.headers.getSetCookie() ?? []) {
    response.headers.append("Set-Cookie", cookie);
  }
  return response;
}

export async function proxy(request: NextRequest) {
  const { pathname, searchParams } = request.nextUrl;
  const hasCookie = request.cookies.has("access_token");

  if (isProtectedPath(pathname) && !hasCookie) {
    const url = request.nextUrl.clone();
    url.pathname = "/";
    return NextResponse.redirect(url);
  }

  const isAuthRoute = AUTH_ROUTES.includes(pathname);
  const missingToken = TOKEN_REQUIRED_ROUTES.includes(pathname) && !searchParams.get("token");
  if (!isAuthRoute && !missingToken) return NextResponse.next();

  // A dead cookie mustn't count as signed in here, or /sign-in bounces straight back
  // to the page that sent the visitor to sign in.
  const sessionDead = hasCookie && (await sessionIsDead(request));
  const signedIn = hasCookie && !sessionDead;

  let response: NextResponse;
  if (isAuthRoute) {
    // Honor ?redirect= (e.g. /sign-in?redirect=/join?code=ABC) so a visitor who's
    // already signed in doesn't lose their destination.
    const redirect = safeRedirectPath(searchParams.get("redirect"));
    response = signedIn
      ? NextResponse.redirect(new URL(redirect ?? "/dashboard", request.nextUrl.origin))
      : NextResponse.next();
  } else {
    const url = request.nextUrl.clone();
    url.pathname = signedIn ? "/dashboard" : "/";
    response = NextResponse.redirect(url);
  }

  return sessionDead ? clearSessionCookie(request, response) : response;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico|.*\\..*|api/).*)"],
};
