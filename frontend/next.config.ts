import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER, PHASE_PRODUCTION_BUILD } from "next/constants";
import { prepareVision } from "./scripts/prepareVision";

const nextConfig: NextConfig = {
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
