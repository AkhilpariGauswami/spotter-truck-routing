const RAW_API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "").trim();

export const API_BASE_URL = (
  RAW_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export const ANALYZE_TIMEOUT_MS = 60000;

export class ApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

function flattenErrorValue(value, prefix = "") {
  if (value == null) return [];
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return [];
    return [prefix ? `${prefix}: ${trimmed}` : trimmed];
  }
  if (Array.isArray(value)) {
    return value.flatMap((item) => flattenErrorValue(item, prefix));
  }
  if (typeof value === "object") {
    return Object.entries(value).flatMap(([key, nested]) => {
      const cleanKey =
        key === "non_field_errors" || key === "detail"
          ? ""
          : key.replace(/_/g, " ");
      const nextPrefix =
        prefix && cleanKey ? `${prefix}.${cleanKey}` : cleanKey || prefix;
      return flattenErrorValue(nested, nextPrefix);
    });
  }
  return [prefix ? `${prefix}: ${String(value)}` : String(value)];
}

function formatBackendError(payload, status) {
  if (payload && typeof payload === "object" && typeof payload.detail === "string") {
    return payload.detail;
  }

  const messages = flattenErrorValue(payload);
  if (messages.length > 0) {
    return messages.join(" • ");
  }

  if (status === 400) {
    return "Invalid route analysis input. Please verify your locations, departure time, and load weight.";
  }
  if (status === 502) {
    return "Upstream routing or geocoding service is temporarily unavailable. Please try again.";
  }
  if (status === 503) {
    return "Weather forecast service (Open-Meteo) is temporarily unavailable. Please try again shortly.";
  }
  return `Request failed with status ${status}.`;
}

async function requestJson(path, { method = "GET", body, signal } = {}) {
  const url = `${API_BASE_URL}${path}`;
  const headers = {
    Accept: "application/json",
  };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  let response;
  try {
    response = await fetch(url, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (err) {
    if (err?.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      `Unable to connect to the dispatch API at ${API_BASE_URL}. Confirm the backend server is running.`,
      0,
      null
    );
  }

  let payload;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      payload = await response.json();
    } catch (err) {
      if (err?.name === "AbortError") {
        throw err;
      }
      payload = null;
    }
  } else {
    try {
      const text = await response.text();
      payload = text ? { detail: text.slice(0, 240) } : null;
    } catch (err) {
      if (err?.name === "AbortError") {
        throw err;
      }
      payload = null;
    }
  }

  if (!response.ok) {
    throw new ApiError(
      formatBackendError(payload, response.status),
      response.status,
      payload
    );
  }

  return payload;
}

export async function checkHealth(signal) {
  return requestJson("/api/health/", { signal });
}

export async function geocodeLocations(query, signal) {
  const trimmed = (query || "").trim();
  if (!trimmed) {
    return [];
  }
  const data = await requestJson(
    `/api/geocode/?q=${encodeURIComponent(trimmed)}`,
    { signal }
  );
  return Array.isArray(data?.results) ? data.results : [];
}

export async function analyzeRoutes(payload, signal) {
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => {
    controller.abort();
  };

  if (signal) {
    if (signal.aborted) {
      controller.abort();
    } else {
      signal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, ANALYZE_TIMEOUT_MS);

  try {
    return await requestJson("/api/routes/analyze/", {
      method: "POST",
      body: payload,
      signal: controller.signal,
    });
  } catch (err) {
    if (err?.name === "AbortError" && timedOut) {
      throw new ApiError(
        "Request timed out after 60 seconds while waiting for the backend server. Please try again.",
        408,
        null
      );
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
    if (signal) {
      signal.removeEventListener("abort", onExternalAbort);
    }
  }
}
