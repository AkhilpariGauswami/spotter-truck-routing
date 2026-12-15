import {
  ArrowUpRight,
  CloudRain,
  MapPin,
  Scale,
  Snowflake,
  Wind,
} from "lucide-react";
import { formatLocalAndUtcTime, getRiskStyle } from "../utils/riskStyles";

export default function CheckpointTimeline({
  route,
  selectedCheckpointIndex,
  onSelectCheckpoint,
}) {
  if (!route) {
    return null;
  }

  const checkpoints = route.checkpoints || [];
  const escalatedCount = checkpoints.filter(
    (cp) => cp.risk?.load_escalated
  ).length;

  return (
    <section
      aria-label="Selected Route Checkpoints"
      className="rounded-xl border border-slate-200 bg-white shadow-xs"
    >
      <div className="flex items-center justify-between border-b border-slate-100 px-3.5 py-2.5">
        <div>
          <h2 className="text-xs font-bold uppercase tracking-wider text-slate-600">
            {route.name} Checkpoints
          </h2>
          <p className="text-[11px] text-slate-400">
            {checkpoints.length} sampled stops • Click to inspect on map
          </p>
        </div>

        {escalatedCount > 0 ? (
          <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
            <Scale className="h-3 w-3" />
            {escalatedCount} Load Escalated
          </span>
        ) : null}
      </div>

      <div className="dispatch-scroll max-h-80 divide-y divide-slate-100 overflow-y-auto">
        {checkpoints.map((cp) => {
          const isSelected = cp.index === selectedCheckpointIndex;
          const level = cp.risk?.level || "Low";
          const riskStyle = getRiskStyle(level);
          const eta = formatLocalAndUtcTime(cp.eta);
          const mileLabel = Number.isInteger(cp.distance_from_start_miles)
            ? cp.distance_from_start_miles
            : cp.distance_from_start_miles.toFixed(1);

          return (
            <button
              key={`${route.route_id}-cp-${cp.index}`}
              type="button"
              onClick={() => onSelectCheckpoint(cp)}
              className={`flex w-full items-start gap-2.5 px-3.5 py-2.5 text-left transition ${
                isSelected ? "bg-sky-50/80" : "hover:bg-slate-50"
              }`}
            >
              {/* Timeline marker dot */}
              <div className="mt-1 flex flex-col items-center">
                <span
                  className={`h-2.5 w-2.5 rounded-full ring-2 ring-white ${riskStyle.dot}`}
                />
              </div>

              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 text-xs font-bold tabular-nums text-slate-900">
                      <MapPin className="h-3 w-3 text-slate-400" />
                      Mile {mileLabel}
                    </span>
                    <span className="text-[11px] tabular-nums text-slate-500">
                      {typeof eta === "string" ? eta : eta.local}
                    </span>
                  </div>

                  <span
                    className={`rounded-md border px-1.5 py-0.5 text-[10px] font-bold ${riskStyle.badge}`}
                  >
                    {level}
                  </span>
                </div>

                {/* Weather metrics + Load Escalated badge */}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-600">
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    <Wind className="h-3 w-3 text-slate-400" />
                    {Number(cp.weather?.wind_mph ?? 0).toFixed(1)} mph
                  </span>
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    <CloudRain className="h-3 w-3 text-sky-500" />
                    {Number(cp.weather?.rain_in_hr ?? 0).toFixed(2)} in/hr
                  </span>
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    <Snowflake className="h-3 w-3 text-indigo-400" />
                    {Number(cp.weather?.snow_in_hr ?? 0).toFixed(2)} in/hr
                  </span>
                </div>

                {cp.risk?.load_escalated ? (
                  <div className="inline-flex items-center gap-1 rounded bg-amber-100/80 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                    <ArrowUpRight className="h-3 w-3 text-amber-700" />
                    Load Escalated ({cp.risk.base_level} → {cp.risk.level})
                  </div>
                ) : null}
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
