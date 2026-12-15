import { useEffect, useMemo } from "react";
import { Flame, Pause, Play } from "lucide-react";
import {
  RISK_LEVELS,
  formatLocalAndUtcTime,
  getRiskStyle,
} from "../utils/riskStyles";

const SCORE_TO_LEVEL = {
  1: "Low",
  2: "Moderate",
  3: "High",
  4: "Severe",
  5: "No Travel",
};

const SLIDER_TICKS = [
  { label: "0h", hour: 0 },
  { label: "+12h", hour: 12 },
  { label: "+24h", hour: 24 },
  { label: "+36h", hour: 36 },
  { label: "+48h", hour: 47 },
];

export function RiskLegend() {
  return (
    <div className="pointer-events-auto rounded-xl border border-slate-200/90 bg-white/90 px-3 py-2 shadow-md backdrop-blur-md">
      <div className="mb-1 text-[10px] font-bold uppercase tracking-wider text-slate-500">
        Weather Risk Legend
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {RISK_LEVELS.map((level) => {
          const style = getRiskStyle(level);
          return (
            <span
              key={level}
              className="inline-flex items-center gap-1.5 text-[11px] font-medium text-slate-700"
            >
              <span className={`h-2.5 w-2.5 rounded-full ${style.dot}`} />
              {level}
            </span>
          );
        })}
      </div>
    </div>
  );
}

export default function HeatmapSlider({
  heatmap,
  heatmapHour,
  onChangeHour,
  showHeatmap,
  onToggleHeatmap,
  isPlaying,
  onTogglePlay,
}) {
  const hours = heatmap?.hours || [];
  const totalHours = hours.length;
  const maxHour = Math.max(0, totalHours - 1);
  const clampedHour = Math.min(Math.max(0, heatmapHour), maxHour);
  const currentFrame = hours[clampedHour];

  useEffect(() => {
    if (!isPlaying || totalHours <= 1) {
      return undefined;
    }
    const interval = setInterval(() => {
      onChangeHour((prev) => (prev + 1) % totalHours);
    }, 350);

    return () => clearInterval(interval);
  }, [isPlaying, totalHours, onChangeHour]);

  const peakRiskLevel = useMemo(() => {
    const points = currentFrame?.points || [];
    if (points.length === 0) return "Low";
    let maxScore = 1;
    for (const pt of points) {
      const score = Number(pt.risk_score || 1);
      if (score > maxScore) maxScore = score;
    }
    return SCORE_TO_LEVEL[maxScore] || "Low";
  }, [currentFrame]);

  if (totalHours === 0) {
    return null;
  }

  const peakStyle = getRiskStyle(peakRiskLevel);
  const timestampInfo = formatLocalAndUtcTime(currentFrame?.timestamp);
  const hourOffset = currentFrame?.hour_offset ?? clampedHour;

  return (
    <div className="pointer-events-auto mx-auto w-full max-w-2xl rounded-2xl border border-slate-200/90 bg-white/92 px-3.5 py-2.5 shadow-xl backdrop-blur-md">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onToggleHeatmap}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-semibold transition ${
              showHeatmap
                ? "border-sky-200 bg-sky-50 text-sky-800"
                : "border-slate-200 bg-slate-100 text-slate-600 hover:bg-slate-200"
            }`}
            aria-pressed={showHeatmap}
          >
            <Flame
              className={`h-3.5 w-3.5 ${
                showHeatmap ? "text-orange-500" : "text-slate-400"
              }`}
            />
            Heatmap {showHeatmap ? "On" : "Off"}
          </button>

          <button
            type="button"
            onClick={onTogglePlay}
            aria-label={isPlaying ? "Pause forecast animation" : "Play 48h forecast animation"}
            className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-slate-900 text-white shadow-2xs transition hover:bg-slate-700"
          >
            {isPlaying ? (
              <Pause className="h-3.5 w-3.5" />
            ) : (
              <Play className="ml-0.5 h-3.5 w-3.5" />
            )}
          </button>

          <div className="flex items-baseline gap-2">
            <span className="rounded-md bg-slate-900 px-1.5 py-0.5 font-mono text-xs font-bold text-white">
              +{hourOffset}h
            </span>
            <span className="text-xs font-medium text-slate-700">
              {typeof timestampInfo === "string"
                ? timestampInfo
                : timestampInfo.combined}
            </span>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <span className="text-[11px] text-slate-500">Corridor Peak:</span>
          <span
            className={`rounded-md border px-2 py-0.5 text-[11px] font-bold ${peakStyle.badge}`}
          >
            {peakRiskLevel}
          </span>
        </div>
      </div>

      {/* Range slider + ticks */}
      <div className="mt-2">
        <input
          type="range"
          min={0}
          max={maxHour}
          step={1}
          value={clampedHour}
          onChange={(e) => onChangeHour(Number(e.target.value))}
          aria-label="0 to 48 hour corridor weather forecast slider"
          className="h-1.5 w-full cursor-pointer appearance-none rounded-lg bg-slate-200 accent-sky-600"
        />

        <div className="mt-1 flex items-center justify-between text-[10px] font-medium text-slate-400">
          {SLIDER_TICKS.map((tick) => {
            const targetHour = Math.min(tick.hour, maxHour);
            const active = clampedHour === targetHour;
            return (
              <button
                key={tick.label}
                type="button"
                onClick={() => onChangeHour(targetHour)}
                className={`rounded px-1 transition hover:text-slate-800 ${
                  active ? "font-bold text-sky-700" : ""
                }`}
              >
                {tick.label}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
