import { type NextRequest, NextResponse } from "next/server";

const API_URL = process.env.API_URL ?? "http://localhost:8000";
const API_KEY = process.env.API_KEY ?? "";

async function proxy(
  req: NextRequest,
  pathSegments: string[],
  method: string,
): Promise<NextResponse> {
  const path = `${pathSegments.filter(Boolean).join("/")}/`;
  const search = req.nextUrl.search;

  // Forward the raw Cookie header from the browser request — simpler and more
  // reliable than reading individual cookies via next/headers
  const cookieHeader = req.headers.get("cookie") ?? "";
  const userAgent = req.headers.get("user-agent") ?? "";
  const forwardedFor = req.headers.get("x-forwarded-for") ?? "";
  // Raw bytes and the browser's own content type, so a multipart file upload arrives intact.
  const body = method !== "GET" ? await req.arrayBuffer() : null;

  const upstream = await fetch(`${API_URL}/${path}${search}`, {
    method,
    redirect: "manual",
    headers: {
      "Content-Type": req.headers.get("content-type") ?? "application/json",
      ...(API_KEY ? { "X-API-Key": API_KEY } : {}),
      ...(cookieHeader ? { Cookie: cookieHeader } : {}),
      ...(userAgent ? { "User-Agent": userAgent } : {}),
      ...(forwardedFor ? { "X-Forwarded-For": forwardedFor } : {}),
    },
    body: body?.byteLength ? body : undefined,
  });

  const isRedirect = upstream.status >= 300 && upstream.status < 400;
  const responseBody = isRedirect || upstream.status === 204 ? null : await upstream.text();
  const res = new NextResponse(responseBody, { status: upstream.status });

  if (isRedirect) {
    const location = upstream.headers.get("location");
    if (location) res.headers.set("Location", location);
  } else {
    res.headers.set("Content-Type", "application/json");
  }

  // getSetCookie keeps each Set-Cookie intact. forEach collapses them into one.
  for (const cookie of upstream.headers.getSetCookie()) {
    res.headers.append("Set-Cookie", cookie);
  }

  return res;
}

export async function GET(req: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  return proxy(req, path, "GET");
}

export async function POST(req: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  return proxy(req, path, "POST");
}

export async function PUT(req: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  return proxy(req, path, "PUT");
}

export async function PATCH(req: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  return proxy(req, path, "PATCH");
}

export async function DELETE(
  req: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const { path } = await params;
  return proxy(req, path, "DELETE");
}
