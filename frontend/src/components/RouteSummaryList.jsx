import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Navigation2,
  ShieldAlert,
} from "lucide-react";
import {
  RISK_LEVELS,
  formatDuration,
  formatLocalAndUtcTime,
  getRiskStyle,
  getRouteArrivalIso,
  getRouteAvgScore,
  getRouteMaxRisk,
} from "../utils/riskStyles";

function RiskStackedBar({ milesByRisk, fallbackDistanceMiles }) {
  const safeMiles = milesByRisk || {};
  const entries = RISK_LEVELS.map((level) => ({
    level,
    miles: Math.max(0, Number(safeMiles[level] || 0)),
  }));

  const sumMiles = entries.reduce((acc, item) => acc + item.miles, 0);
  const totalDenominator =
    sumMiles > 0 ? sumMiles : Math.max(1, Number(fallbackDistanceMiles || 1));

  const nonZeroEntries = entries.filter((item) => item.miles > 0);

  return (
    <div className="space-y-1.5">
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-slate-100">
        {entries.map(({ level, miles }) => {
          if (miles <= 0) return null;
          const pct = (miles / totalDenominator) * 100;
          const style = getRiskStyle(level);
          return (
            <div
              key={level}
              style={{ width: `${pct}%` }}
              title={`${level}: ${miles.toFixed(1)} mi`}
              className={`${style.bar} transition-all duration-300`}
            />
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {(nonZeroEntries.length > 0
          ? nonZeroEntries
          : [{ level: "Low", miles: Number(fallbackDistanceMiles || 0) }]
        ).map(({ level, miles }) => {
          const style = getRiskStyle(level);
          return (
            <span
              key={level}
              className="inline-flex items-center gap-1 text-[11px] text-slate-600"
            >
              <span className={`h-2 w-2 rounded-full ${style.dot}`} />
              <span className="font-medium text-slate-700">{level}</span>
              <span className="tabular-nums text-slate-500">
                {miles.toFixed(1)} mi
              </span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

export default function RouteSummaryList({
  routes,
  selectedRouteId,
  onSelectRoute,
  allRoutesUnsafe,
  departureTime,
}) {
  if (!routes || routes.length === 0) {
    return null;
  }

  return (
    <section aria-label="Analyzed Routes" className="space-y-3">
      <div className="flex items-center justify-between px-0.5">
        <h2 className="text-xs font-bold uppercase tracking-wider text-slate-500">
          Ranked Corridors ({routes.length})
        </h2>
        <span className="text-[11px] text-slate-400">
          Click to inspect on map
        </span>
      </div>

      {allRoutesUnsafe ? (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border-2 border-red-300 bg-red-50 p-3 text-red-900 shadow-xs"
        >
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-700" />
          <p className="text-xs font-semibold leading-relaxed">
            All routes include No Travel conditions — delay departure or reduce
            exposure.
          </p>
        </div>
      ) : null}

      <div className="space-y-2.5">
        {routes.map((route) => {
          const summary = route.risk_summary || {};
          const isSelected = route.route_id === selectedRouteId;
          const hasNoTravel = Boolean(summary.has_no_travel);
          const isRecommended =
            !allRoutesUnsafe &&
            !hasNoTravel &&
            Boolean(summary.is_recommended ?? summary.recommended);
          const distanceMiles = Number(route.distance_miles || 0);
          const maxRisk = getRouteMaxRisk(route);
          const maxRiskStyle = getRiskStyle(maxRisk);
          const avgScore = getRouteAvgScore(route);
          const arrivalIso = getRouteArrivalIso(route, departureTime);
          const arrivalFormatted = formatLocalAndUtcTime(arrivalIso);

          return (
            <button
              key={route.route_id}
              type="button"
              onClick={() => onSelectRoute(route.route_id)}
              className={`w-full rounded-xl border p-3.5 text-left transition ${
                isSelected
                  ? "border-sky-500 bg-white ring-2 ring-sky-500/20 shadow-sm"
                  : "border-slate-200 bg-white hover:border-slate-300 hover:shadow-xs"
              }`}
            >
              {/* Header row: Name, status badge, max risk */}
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-bold text-slate-900">
                      {route.name}
                    </span>
                    {isRecommended ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-800">
                        <CheckCircle2 className="h-3 w-3 text-emerald-600" />
                        Recommended
                      </span>
                    ) : null}
                    {hasNoTravel ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-red-900 bg-red-950 px-2 py-0.5 text-[11px] font-semibold text-red-50">
                        <AlertTriangle className="h-3 w-3 text-red-300" />
                        No Travel
                      </span>
                    ) : null}
                    {route.is_detour_fallback ? (
                      <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                        Detour
                      </span>
                    ) : null}
                  </div>
                  {route.summary ? (
                    <p className="mt-0.5 truncate text-xs text-slate-500">
                      via {route.summary}
                    </p>
                  ) : null}
                </div>

                <span
                  className={`shrink-0 rounded-md border px-2 py-0.5 text-[11px] font-semibold ${maxRiskStyle.badge}`}
                >
                  Max: {maxRisk}
                </span>
              </div>

              {/* Key metrics row */}
              <div className="mt-2.5 grid grid-cols-3 gap-2 rounded-lg bg-slate-50 px-2.5 py-2 text-xs">
                <div>
                  <div className="text-[10px] font-medium uppercase text-slate-400">
                    Distance
                  </div>
                  <div className="font-semibold tabular-nums text-slate-800">
                    {distanceMiles >= 100
                      ? `${Math.round(distanceMiles).toLocaleString()} mi`
                      : `${distanceMiles.toFixed(1)} mi`}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] font-medium uppercase text-slate-400">
                    Drive Time
                  </div>
                  <div className="flex items-center gap-1 font-semibold tabular-nums text-slate-800">
                    <Clock className="h-3 w-3 text-slate-400" />
                    {formatDuration(route.duration_minutes)}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] font-medium uppercase text-slate-400">
                    Avg Risk
                  </div>
                  <div className="font-semibold tabular-nums text-slate-800">
                    {avgScore.toFixed(2)}{" "}
                    <span className="text-[10px] font-normal text-slate-400">
                      / 5.0
                    </span>
                  </div>
                </div>
              </div>

              {/* Arrival ETA */}
              <div className="mt-2 flex items-center justify-between text-[11px] text-slate-500">
                <span className="inline-flex items-center gap-1">
                  <Navigation2 className="h-3 w-3 text-slate-400" />
                  Arrival ETA
                </span>
                <span
                  className="font-medium tabular-nums text-slate-700"
                  title={arrivalIso || undefined}
                >
                  {typeof arrivalFormatted === "string"
                    ? arrivalFormatted
                    : arrivalFormatted.combined}
                </span>
              </div>

              {/* Stacked Horizontal Risk Bar */}
              <div className="mt-2.5">
                <RiskStackedBar
                  milesByRisk={summary.miles_by_risk}
                  fallbackDistanceMiles={route.distance_miles}
                />
              </div>

              {/* Recommendation Reason */}
              {summary.recommendation_reason ? (
                <div
                  className={`mt-2.5 rounded-lg border px-2.5 py-1.5 text-[11px] leading-relaxed ${
                    hasNoTravel
                      ? "border-red-200 bg-red-50/70 text-red-900"
                      : isRecommended
                        ? "border-emerald-200 bg-emerald-50/70 text-emerald-900"
                        : "border-slate-200/80 bg-slate-50 text-slate-700"
                  }`}
                >
                  {summary.recommendation_reason}
                </div>
              ) : null}
            </button>
          );
        })}
      </div>
    </section>
  );
}
