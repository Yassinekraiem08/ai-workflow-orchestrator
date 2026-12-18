/** @type {import('next').NextConfig} */
module.exports = {
  poweredByHeader: false,
  env: { NEXT_PUBLIC_EVAL_INTERVAL: process.env.VERCEL_ENV === "preview" ? "3200" : "13000" },
  agentRules: false,
  experimental: { agentUpgrade: false },
  devIndicators: false,
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'; object-src 'none'; base-uri 'self'" },
      ],
    }];
  },
};
