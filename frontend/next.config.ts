import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER, PHASE_PRODUCTION_BUILD } from "next/constants";
import { prepareVision } from "./scripts/prepareVision";

const nextConfig: NextConfig = {
  // Keep the guest return cookie first-party when the API is on Render.
  async rewrites() {
    const api = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");
    return ["/auth/demo", "/auth/demo/remember"].map(source => ({ source, destination: api + source }));
  },
  turbopack: {
    root: __dirname,
  },
};

export default async function config(phase: string): Promise<NextConfig> {
  if (phase === PHASE_PRODUCTION_BUILD || phase === PHASE_DEVELOPMENT_SERVER) {
    await prepareVision(__dirname);
  }
  return nextConfig;
}
