import { getVercelOidcToken } from "@vercel/oidc";
import { createPlanner } from "@/lib/gateway";

export const runtime = "nodejs";
export const maxDuration = 25;

// Resolve the deployment identity inside each request so it can rotate.
export const POST = createPlanner({ getToken: () => getVercelOidcToken() });
