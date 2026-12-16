import { useCallback, useMemo, useState } from "react";
import { Truck } from "lucide-react";
import { analyzeRoutes } from "./api/client";
import CheckpointTimeline from "./components/CheckpointTimeline";
import HeatmapSlider from "./components/HeatmapSlider";
import MapView from "./components/MapView";
import RouteSummaryList from "./components/RouteSummaryList";
import TripForm from "./components/TripForm";

export default function App() {
  const [analysisResult, setAnalysisResult] = useState(null);
  const [selectedRouteId, setSelectedRouteId] = useState(null);
  const [selectedCheckpointIndex, setSelectedCheckpointIndex] = useState(null);
  const [focusedCheckpoint, setFocusedCheckpoint] = useState(null);
  const [heatmapHour, setHeatmapHour] = useState(0);
  const [showHeatmap, setShowHeatmap] = useState(true);
  const [isPlayingHeatmap, setIsPlayingHeatmap] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [showColdStartHint, setShowColdStartHint] = useState(false);
  const [errorMessage, setErrorMessage] = useState(null);

  const selectedRoute = useMemo(() => {
    const routes = analysisResult?.routes || [];
    if (!routes.length) return null;
    return (
      routes.find((r) => r.route_id === selectedRouteId) || routes[0] || null
    );
  }, [analysisResult, selectedRouteId]);

  const handleAnalyze = useCallback(async (payload) => {
    setIsLoading(true);
    setShowColdStartHint(false);
    setErrorMessage(null);
    setIsPlayingHeatmap(false);

    const slowTimer = setTimeout(() => {
      setShowColdStartHint(true);
    }, 5000);

    try {
      const data = await analyzeRoutes(payload);
      setAnalysisResult(data);
      const initialRouteId =
        data?.recommended_route_id || data?.routes?.[0]?.route_id || null;
      setSelectedRouteId(initialRouteId);
      setSelectedCheckpointIndex(null);
      setFocusedCheckpoint(null);
      setHeatmapHour(0);
      setShowHeatmap(true);
    } catch (err) {
      setErrorMessage(
        err?.message || "Failed to analyze routes. Please try again."
      );
    } finally {
      clearTimeout(slowTimer);
      setShowColdStartHint(false);
      setIsLoading(false);
    }
  }, []);

  const handleSelectRoute = useCallback((routeId) => {
    setSelectedRouteId(routeId);
    setSelectedCheckpointIndex(null);
    setFocusedCheckpoint(null);
  }, []);

  const handleSelectCheckpointFromList = useCallback((checkpoint) => {
    setSelectedCheckpointIndex(checkpoint.index);
    setFocusedCheckpoint({
      checkpoint,
      nonce: Date.now() + Math.random(),
    });
  }, []);

  const handleCheckpointMapClick = useCallback((cpIndex) => {
    setSelectedCheckpointIndex(cpIndex);
  }, []);

  return (
    <div className="flex min-h-screen flex-col bg-slate-50 text-slate-900 lg:h-screen lg:flex-row lg:overflow-hidden">
      {/* Left Dispatch Sidebar */}
      <aside className="flex w-full shrink-0 flex-col border-b border-slate-200 bg-slate-50 lg:h-screen lg:w-[410px] lg:border-r lg:border-b-0">
        {/* Console Brand Header */}
        <header className="flex shrink-0 items-center justify-between border-b border-slate-200 bg-white px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-900 text-white shadow-2xs">
              <Truck className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-sm font-bold tracking-tight text-slate-900">
                Weather-Aware Truck Routing
              </h1>
              <p className="text-[11px] text-slate-500">
                Corridor Risk Dispatch Console
              </p>
            </div>
          </div>

          {analysisResult ? (
            <span className="rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-semibold text-sky-700">
              {Math.round(Number(analysisResult.load_weight_lbs) || 0).toLocaleString()} lb
            </span>
          ) : null}
        </header>

        {/* Scrollable Sidebar Body */}
        <div className="dispatch-scroll flex-1 space-y-4 overflow-y-auto p-3.5">
          <TripForm
            onAnalyze={handleAnalyze}
            isLoading={isLoading}
            showColdStartHint={showColdStartHint}
            errorMessage={errorMessage}
            onDismissError={() => setErrorMessage(null)}
          />

          {analysisResult ? (
            <>
              <RouteSummaryList
                routes={analysisResult.routes}
                selectedRouteId={selectedRoute?.route_id}
                onSelectRoute={handleSelectRoute}
                allRoutesUnsafe={Boolean(analysisResult.all_routes_unsafe)}
                departureTime={analysisResult.departure_time}
              />

              <CheckpointTimeline
                route={selectedRoute}
                selectedCheckpointIndex={selectedCheckpointIndex}
                onSelectCheckpoint={handleSelectCheckpointFromList}
              />
            </>
          ) : null}
        </div>
      </aside>

      {/* Right Full-Height Map Viewport */}
      <main className="relative h-[60vh] min-h-[420px] w-full shrink-0 overflow-hidden lg:h-screen lg:min-h-0 lg:flex-1">
        <MapView
          analysisResult={analysisResult}
          selectedRouteId={selectedRoute?.route_id}
          onSelectRoute={handleSelectRoute}
          heatmapHour={heatmapHour}
          showHeatmap={showHeatmap}
          focusedCheckpoint={focusedCheckpoint}
          onCheckpointHoverOrClick={handleCheckpointMapClick}
        />

        {analysisResult?.heatmap?.hours?.length > 0 ? (
          <div className="pointer-events-none absolute inset-x-3 bottom-3 z-20">
            <HeatmapSlider
              heatmap={analysisResult.heatmap}
              heatmapHour={heatmapHour}
              onChangeHour={setHeatmapHour}
              showHeatmap={showHeatmap}
              onToggleHeatmap={() => setShowHeatmap((prev) => !prev)}
              isPlaying={isPlayingHeatmap}
              onTogglePlay={() => setIsPlayingHeatmap((prev) => !prev)}
            />
          </div>
        ) : null}
      </main>
    </div>
  );
}
