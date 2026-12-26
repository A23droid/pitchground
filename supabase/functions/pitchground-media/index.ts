// Only the Render API can request signed URLs. No Storage admin key leaves Supabase.
import { createClient } from "npm:@supabase/supabase-js@2.95.3";
import { timingSafeEqual } from "node:crypto";

const bucket = "attempt-media";
const mediaPath = /^[A-Za-z0-9_-]{1,80}\/[A-Za-z0-9_-]{1,80}\/(audio|video)-[a-f0-9]{32}\.(webm|wav|mp4|m4a|mp3|ogg|mov|flac)$/;
// For deployments without a secret-management API, inject only a token digest at build time.
const expected = Deno.env.get("PITCHGROUND_MEDIA_TOKEN_SHA256") ?? "__MEDIA_TOKEN_DIGEST__";
const encoder = new TextEncoder();

async function authorized(request: Request): Promise<boolean> {
  const token = /^Bearer ([0-9a-f]{64})$/.exec(request.headers.get("authorization") ?? "")?.[1];
  if (!token || !/^[0-9a-f]{64}$/.test(expected)) return false;
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(token)));
  const hex = Array.from(hash, (x) => x.toString(16).padStart(2, "0")).join("");
  return timingSafeEqual(encoder.encode(hex), encoder.encode(expected));
}

Deno.serve(async (request) => {
  if (request.method !== "POST") return new Response(null, { status: 405 });
  if (!await authorized(request)) return new Response(null, { status: 401 });

  const body = await request.json().catch(() => null);
  if (typeof body?.path !== "string" || !mediaPath.test(body.path) ||
      !["upload", "download"].includes(body.action)) {
    return new Response(null, { status: 400 });
  }
  try {
    const key = JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS") ?? "{}").default ??
      Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    const objects = createClient(Deno.env.get("SUPABASE_URL")!, key, {
      auth: { persistSession: false, autoRefreshToken: false },
    }).storage.from(bucket);
    const { data, error } = body.action === "upload"
      ? await objects.createSignedUploadUrl(body.path, { upsert: false })
      : await objects.createSignedUrl(body.path, 120);
    if (error || !data?.signedUrl) return new Response(null, { status: 502 });
    return Response.json({ url: data.signedUrl }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return new Response(null, { status: 502 });
  }
});
