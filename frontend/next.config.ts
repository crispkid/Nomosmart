import type { NextConfig } from "next";

function allowedDevOrigins() {
  const configured = process.env.FRONTEND_ALLOWED_DEV_ORIGINS
    ?.split(",")
    .map((origin) => origin.trim())
    .filter(Boolean);
  if (configured?.length) return configured;
  try {
    const appOrigin = process.env.FRONTEND_APP_ORIGIN ?? process.env.NEXT_PUBLIC_APP_ORIGIN ?? "http://127.0.0.1:3000";
    return [new URL(appOrigin).hostname];
  } catch {
    return [];
  }
}

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // OPT424-042: container builds ship the traced standalone server only.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  logging: { incomingRequests: { ignore: [/\/auth\//] } },
  distDir: process.env.NODE_ENV === "development" ? ".next-dev" : ".next",
  typescript: {
    tsconfigPath: process.env.NODE_ENV === "development" ? "tsconfig.dev.json" : "tsconfig.json"
  },
  allowedDevOrigins: allowedDevOrigins(),
  // CHG-535 AUTHFIX535-007 (Q3 A): NomoSmart is never shown inside another site's frame, and content types are not guessed.
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "X-Content-Type-Options", value: "nosniff" },
      ],
    }];
  }
};

export default nextConfig;
