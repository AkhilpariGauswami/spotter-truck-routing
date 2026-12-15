export const RISK_LEVELS = ["Low", "Moderate", "High", "Severe", "No Travel"];

export const RISK_COLORS = {
  Low: "#10b981",
  Moderate: "#f59e0b",
  High: "#f97316",
  Severe: "#ef4444",
  "No Travel": "#7f1d1d",
};

export const RISK_STYLES = {
  Low: {
    hex: "#10b981",
    badge: "bg-emerald-50 text-emerald-800 border-emerald-200",
    dot: "bg-emerald-500",
    bar: "bg-emerald-500",
    text: "text-emerald-700",
    ring: "ring-emerald-200",
  },
  Moderate: {
    hex: "#f59e0b",
    badge: "bg-amber-50 text-amber-800 border-amber-200",
    dot: "bg-amber-500",
    bar: "bg-amber-500",
    text: "text-amber-700",
    ring: "ring-amber-200",
  },
  High: {
    hex: "#f97316",
    badge: "bg-orange-50 text-orange-800 border-orange-200",
    dot: "bg-orange-500",
    bar: "bg-orange-500",
    text: "text-orange-700",
    ring: "ring-orange-200",
  },
  Severe: {
    hex: "#ef4444",
    badge: "bg-red-50 text-red-800 border-red-200",
    dot: "bg-red-500",
    bar: "bg-red-500",
    text: "text-red-700",
    ring: "ring-red-200",
  },
  "No Travel": {
    hex: "#7f1d1d",
    badge: "bg-red-950 text-red-50 border-red-900",
    dot: "bg-red-900",
    bar: "bg-red-900",
    text: "text-red-900",
    ring: "ring-red-300",
  },
};

export function getRiskStyle(level) {
  return RISK_STYLES[level] || RISK_STYLES.Low;
}

export function getRiskColor(level) {
  return RISK_COLORS[level] || RISK_COLORS.Low;
}

export function formatDuration(durationMinutes) {
  const totalMinutes = Math.max(0, Math.round(Number(durationMinutes) || 0));
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) {
    return `${minutes}m`;
  }
  return `${hours}h ${minutes}m`;
}

export function formatLocalAndUtcTime(isoString) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return String(isoString);

  const localStr = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);

  const utcHours = String(date.getUTCHours()).padStart(2, "0");
  const utcMinutes = String(date.getUTCMinutes()).padStart(2, "0");
  return {
    local: localStr,
    utc: `${utcHours}:${utcMinutes} UTC`,
    combined: `${localStr} (${utcHours}:${utcMinutes}Z)`,
  };
}

export function getNextRoundedHourLocalValue() {
  const now = new Date();
  const rounded = new Date(now.getTime());
  rounded.setMinutes(0, 0, 0);
  rounded.setHours(rounded.getHours() + 1);

  const year = rounded.getFullYear();
  const month = String(rounded.getMonth() + 1).padStart(2, "0");
  const day = String(rounded.getDate()).padStart(2, "0");
  const hours = String(rounded.getHours()).padStart(2, "0");
  const minutes = String(rounded.getMinutes()).padStart(2, "0");
  return `${year}-${month}-${day}T${hours}:${minutes}`;
}

export function localInputToUtcIso(localValue) {
  if (!localValue) {
    return new Date().toISOString();
  }
  const parsed = new Date(localValue);
  if (Number.isNaN(parsed.getTime())) {
    return new Date().toISOString();
  }
  return parsed.toISOString();
}

export function getRouteMaxRisk(route) {
  return (
    route?.risk_summary?.max_risk_level ||
    route?.risk_summary?.max_level ||
    "Low"
  );
}

export function getRouteAvgScore(route) {
  const summary = route?.risk_summary;
  if (!summary) return 1.0;
  const val =
    summary.average_risk_score ?? summary.weighted_score ?? 1.0;
  return Number(val);
}

export function getRouteArrivalIso(route, fallbackDepartureIso) {
  const checkpoints = route?.checkpoints;
  if (Array.isArray(checkpoints) && checkpoints.length > 0) {
    return checkpoints[checkpoints.length - 1].eta;
  }
  if (fallbackDepartureIso && Number.isFinite(route?.duration_seconds)) {
    const dep = Date.parse(fallbackDepartureIso);
    if (!Number.isNaN(dep)) {
      return new Date(dep + route.duration_seconds * 1000).toISOString();
    }
  }
  return null;
}
