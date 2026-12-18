import assert from "node:assert/strict";
import { test } from "node:test";
import { createPlanner } from "../lib/gateway.ts";

const origin = "https://orchestrator.example";
const model = "nvidia/nemotron-3.5-lightning-free";
const secret = "stub-identity";
const ticket = { input: "The checkout service has returned HTTP 503 for all requests for 5 minutes." };
const proposal = {
  kind: "ticket", priority: "P1", title: "Checkout unavailable",
  reason: "All requests failed for five minutes.", action: "pagerduty_incident",
  message: "Investigate HTTP 503 errors on checkout.",
};

function request(data = ticket, headers = {}) {
  return new Request(origin + "/api/plan", {
    method: "POST", body: JSON.stringify(data),
    headers: { origin, "content-type": "application/json", ...headers },
  });
}

// No OIDC or network access is needed to run this suite.
function fixture({
  models = [{ id: model, pricing: { input: 0, output: "0.00" } }],
  getToken = async () => secret, status = 200, plan = proposal, finish = "stop",
} = {}) {
  let clock = 0;
  const calls = [];
  const handle = createPlanner({
    getToken, now: () => clock,
    fetchImpl: async (url, options) => {
      calls.push(new Request(url, options));
      if (url.endsWith("/models")) return Response.json({ data: models });
      if (status !== 200) return Response.json({ error: secret }, { status });
      const choice = { message: { content: JSON.stringify(plan) }, finish_reason: finish };
      return Response.json({ choices: [choice] });
    },
  });
  return { handle, calls, advance: ms => { clock += ms; } };
}

async function expectError(response, status) {
  assert.equal(response.status, status);
  const body = await response.json();
  assert.deepEqual(Object.keys(body), ["error"]);
  assert.ok(body.error && !body.error.includes(secret) && !body.error.includes(ticket.input));
}

test("the gateway returns a proposal for review without sending a notification", async () => {
  const { handle, calls } = fixture();
  const response = await handle(request());
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "no-store");
  const { latencyMs, ...data } = await response.json();
  assert.ok(Number.isInteger(latencyMs) && latencyMs >= 0);
  assert.deepEqual(data, { ...proposal, model });
  assert.deepEqual(calls.map(r => r.url), [
    "https://ai-gateway.vercel.sh/v1/models",
    "https://ai-gateway.vercel.sh/v1/chat/completions",
  ]);
  assert.equal(calls[0].headers.has("authorization"), false);
  assert.equal(calls[1].headers.get("authorization"), "Bearer " + secret);
  const payload = await calls[1].json();
  assert.equal(payload.model, model);
  assert.equal(payload.messages[1].content, ticket.input);
  assert.ok(!JSON.stringify(payload).includes(secret));
  assert.equal(payload.response_format.json_schema.strict, true);
  assert.equal(payload.tools, undefined);
});

test("only bounded synthetic input is allowed, with no client overrides", async () => {
  const { handle, calls } = fixture();
  for (const body of [null, { input: 42 }, { input: "  " }, { input: "x".repeat(1601) },
    { ...ticket, model: "paid" }, { ...ticket, url: "https://example.invalid" }]) {
    await expectError(await handle(request(body)), 400);
  }
  await expectError(await handle(request(ticket, { origin: "https://unrelated.example" })), 403);
  await expectError(await handle(request(ticket, { "content-type": "text/plain" })), 415);
  await expectError(await handle(request(ticket, { "content-length": "30000" })), 413);
  const padded = new Request(origin + "/api/plan", {
    method: "POST", body: " ".repeat(11_000) + JSON.stringify(ticket),
    headers: { origin, "content-type": "application/json" },
  });
  await expectError(await handle(padded), 400);
  assert.equal(calls.length, 0);
});

test("cancelling a request stops a stalled identity lookup before inference", async () => {
  const controller = new AbortController();
  const { handle, calls } = fixture({
    getToken: () => new Promise(() => queueMicrotask(() => controller.abort())),
  });
  const pending = new Request(request(), { signal: controller.signal });
  await expectError(await handle(pending), 504);
  assert.equal(calls.length, 0);
});

test("missing identity or unconfirmed free pricing never generates a completion", async () => {
  const offline = fixture({ getToken: async () => { throw new Error(secret); } });
  await expectError(await offline.handle(request()), 503);
  assert.equal(offline.calls.length, 0);
  for (const models of [[], [{ id: model }], [{ id: model, pricing: { input: "0" } }],
    [{ id: model, pricing: { input: "0", output: 0.001 } }],
    [{ id: model, pricing: { input: "0.01", output: 0 } }],
    [{ id: model, pricing: { input: [], output: "0" } }]]) {
    const { handle, calls } = fixture({ models });
    await expectError(await handle(request()), 503);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, "GET");
  }
});

test("invalid or truncated plans and provider errors fail without echoing the payload", async () => {
  for (const patch of [
    { kind: "event" }, { priority: "P0" }, { title: "x".repeat(79) }, { reason: " " },
    { action: "send_email" }, { message: secret.repeat(50) }, { extra: secret },
  ]) {
    const { handle } = fixture({ plan: { ...proposal, ...patch } });
    await expectError(await handle(request()), 422);
  }
  await expectError(await fixture({ finish: "length" }).handle(request()), 422);
  await expectError(await fixture({ status: 502 }).handle(request()), 503);
  await expectError(await fixture({ status: 429 }).handle(request()), 429);
});

test("a per-client and per-instance budget limit requests before contacting the model", async () => {
  const { handle, calls, advance } = fixture();
  for (let i = 1; i <= 6; i++) {
    const send = () => handle(request(ticket, { "x-vercel-forwarded-for": "192.0.2." + i }));
    for (let j = 0; j < 5; j++) assert.equal((await send()).status, 200);
    await expectError(await send(), 429);
  }
  await expectError(await handle(request()), 429);
  assert.equal(calls.length, 60);
  advance(60_000);
  assert.equal((await handle(request())).status, 200);
});
