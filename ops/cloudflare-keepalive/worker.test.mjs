import assert from "node:assert/strict";
import test from "node:test";
import { route } from "./worker.mjs";

const env = { PRIMARY_ORIGIN: "https://a.example", BACKUP_ORIGIN: "https://b.example" };
const opening = new Date("2026-12-16T08:00:00+08:00");
const request = () => new Request("https://site.example/api/v1/courses?page=1");
const health = () => Response.json({
  data: { status: "ok", database: { status: "ok" }, vector_store: { status: "ok" } },
});

test("closed hours never reach an origin, including midnight", async () => {
  for (const [time, seconds] of [["00:00:00", 28800], ["07:59:59", 1]]) {
    let calls = 0;
    const now = new Date("2026-12-17T" + time + "+08:00");
    const result = await route(request(), env, now, () => { calls++; });
    assert.equal(calls, 0);
    assert.equal(result.status, 503);
    assert.equal(result.headers.get("Retry-After"), String(seconds));
  }
});

test("primary handles both ends of the service window without waking backup", async () => {
  for (const time of [opening, new Date("2026-12-16T23:59:59+08:00")]) {
    const calls = [];
    const result = await route(request(), env, time, async input => {
      calls.push(input.url ?? input.href);
      return input instanceof URL ? health() : new Response("ok");
    });
    assert.deepEqual(calls, ["https://a.example/health", "https://a.example/api/v1/courses?page=1"]);
    assert.equal(await result.text(), "ok");
  }
});

test("a degraded database skips A before forwarding a single authenticated write", async () => {
  const post = new Request("https://site.example/api/v1/items", {
    method: "POST", headers: { Authorization: "Bearer test" }, body: "example",
  });
  const writes = [];
  const result = await route(post, env, opening, async input => {
    if (input instanceof URL) {
      return input.hostname === "a.example"
        ? Response.json({ data: { status: "degraded" } }) : health();
    }
    writes.push([input.url, input.headers.get("Authorization"), await input.text()]);
    return new Response("saved");
  });
  assert.equal(result.status, 200);
  assert.deepEqual(writes, [["https://b.example/api/v1/items", "Bearer test", "example"]]);
});

test("an ambiguous write failure is never replayed", async () => {
  let writes = 0;
  const post = new Request(request().url, { method: "POST", body: "data" });
  const response = await route(post, env, opening, async input => {
    if (input instanceof URL) return health();
    writes++;
    throw new Error("network failure");
  });
  assert.equal(writes, 1);
  assert.equal(response.status, 503);
});

test("gateway failure retries reads, while an application error is returned directly", async () => {
  for (const status of [502, 401, 429]) {
    const response = await route(request(), env, opening, async input => {
      if (input instanceof URL) return health();
      return new Response(null, { status: input.url.startsWith(env.PRIMARY_ORIGIN) ? status : 200 });
    });
    assert.equal(response.status, status === 502 ? 200 : status);
  }
});

test("unavailable origins and invalid health pages fail closed", async () => {
  const response = await route(request(), env, opening, async input => {
    if (input.hostname === "a.example") throw new Error("offline");
    return new Response("<html>not ready</html>");
  });
  assert.equal(response.status, 503);
  assert.equal((await response.json()).success, false);
});
