function unavailable(request, message, retryAfter) {
  const isApi = new URL(request.url).pathname.startsWith("/api/");
  const headers = {
    "Cache-Control": "no-store",
    "Retry-After": String(retryAfter),
    "Content-Type": isApi ? "application/json" : "text/plain; charset=utf-8",
  };
  const body = isApi
    ? JSON.stringify({ success: false, error: { code: "SERVICE_UNAVAILABLE", message } })
    : message;
  return new Response(request.method === "HEAD" ? null : body, { status: 503, headers });
}

async function healthy(origin, send) {
  try {
    const response = await send(new URL("/health", origin), {
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(45_000),
    });
    if (!response.ok) return false;
    const { data } = await response.json();
    return data?.status === "ok" && data.database?.status === "ok"
      && data.vector_store?.status === "ok";
  } catch {
    return false;
  }
}

function forward(request, origin, send) {
  const incoming = new URL(request.url);
  const target = new URL(origin);
  // Assign the path separately so a leading double slash cannot replace the host.
  target.pathname = incoming.pathname;
  target.search = incoming.search;
  const upstream = new Request(target, request);
  upstream.headers.delete("Host");
  return send(upstream, { redirect: "manual", cache: "no-store" });
}

export async function route(request, env, now = new Date(), send = fetch) {
  // Beijing 08:00–24:00 corresponds to UTC 00:00–16:00.
  if (now.getUTCHours() >= 16) {
    const untilOpen = 86400 - Math.floor(now.getTime() / 1000) % 86400;
    return unavailable(request, "服务时间为北京时间每天 08:00 至 24:00，请稍后再访问。", untilOpen);
  }

  const canRetry = request.method === "GET" || request.method === "HEAD";
  const origins = [env.PRIMARY_ORIGIN, env.BACKUP_ORIGIN].filter(Boolean);
  for (const origin of origins) {
    if (!(await healthy(origin, send))) continue;
    try {
      const response = await forward(request, origin, send);
      if (!canRetry || ![502, 503, 504].includes(response.status)) return response;
      await response.body?.cancel();
    } catch {
      // A lost response does not tell us whether the database committed the write.
      if (!canRetry) {
        return unavailable(request, "连接中断，请先核对操作结果，避免重复提交。", 30);
      }
    }
  }
  return unavailable(request, "服务暂时不可用，请稍后再试。", 30);
}

export default {
  fetch(request, env) {
    return route(request, env);
  },
};
