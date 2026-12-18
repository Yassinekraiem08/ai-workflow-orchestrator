import { getVercelOidcToken } from "@vercel/oidc";
import { createPlanner } from "@/lib/gateway";
import dev from "@/lib/triage.json";
import holdout from "@/lib/holdout.json";

export const runtime = "nodejs";
export const maxDuration = 25;
const cases = new Set([...dev, ...holdout].map(({ input }) => input));
const plan = createPlanner({
  getToken: () => getVercelOidcToken(),
  perClient: 20,
});

// Only the fixed synthetic suite runs at the preview cadence. Production
// evaluations go through the standard planner and its five-request limit.
export async function POST(request: Request) {
  if (process.env.VERCEL_ENV !== "preview")
    return new Response(null, { status: 404 });
  const size = Number(request.headers.get("content-length"));
  if (!size || size > 10000) return new Response(null, { status: 413 });
  const item = await request
    .clone()
    .json()
    .catch(() => null);
  if (!item || !cases.has(item.input))
    return new Response(null, { status: 400 });
  return plan(request);
}
