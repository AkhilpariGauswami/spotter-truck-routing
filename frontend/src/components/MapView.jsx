import { useEffect, useMemo, useRef } from "react";
import {
  LngLatBounds,
  Map as MapLibreMap,
  Marker,
  NavigationControl,
  Popup,
  setWorkerUrl,
} from "maplibre-gl";
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

setWorkerUrl(maplibreWorkerUrl);
import { Compass, Route } from "lucide-react";
import {
  formatLocalAndUtcTime,
  getRiskColor,
  getRouteMaxRisk,
} from "../utils/riskStyles";
import { RiskLegend } from "./HeatmapSlider";

const BASEMAP_STYLE_URL =
  "https://basemaps.cartocdn.com/gl/positron-gl-style/style.json";
const DEFAULT_CENTER = [-98.5, 39.8];
const DEFAULT_ZOOM = 3.8;
const EMPTY_FC = { type: "FeatureCollection", features: [] };

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function buildCheckpointPopupHtml(props) {
  const level = props.risk_level || "Low";
  const color = getRiskColor(level);
  const mileRaw = Number(props.distance_from_start_miles ?? 0);
  const mileLabel = Number.isInteger(mileRaw)
    ? `${mileRaw}`
    : mileRaw.toFixed(1);
  const etaInfo = formatLocalAndUtcTime(props.eta);
  const etaText = typeof etaInfo === "string" ? etaInfo : etaInfo.combined;

  const isEscalated =
    props.load_escalated === true || props.load_escalated === "true";
  const baseLevel = props.base_level || level;

  const windMph = Number(props.wind_mph ?? 0).toFixed(1);
  const rainInHr = Number(props.rain_in_hr ?? 0).toFixed(2);
  const snowInHr = Number(props.snow_in_hr ?? 0).toFixed(2);

  const badgeTextColor = level === "No Travel" ? "#fef2f2" : "#ffffff";

  return `
    <div style="min-width: 225px; max-width: 280px; font-family: Inter, system-ui, sans-serif; color: #0f172a;">
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px;">
        <div>
          <div style="font-size: 12px; font-weight: 700;">Mile ${escapeHtml(mileLabel)}</div>
          <div style="font-size: 11px; color: #64748b;">${escapeHtml(etaText)}</div>
        </div>
        <span style="background: ${color}; color: ${badgeTextColor}; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 9999px; white-space: nowrap;">
          ${escapeHtml(level)}
        </span>
      </div>

      ${
        isEscalated
          ? `<div style="margin-bottom: 6px; padding: 4px 8px; border-radius: 6px; background: #fef3c7; border: 1px solid #fcd34d; color: #92400e; font-size: 11px; font-weight: 600;">
              Load Escalated: Base ${escapeHtml(baseLevel)} → ${escapeHtml(level)}
            </div>`
          : ""
      }

      <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; padding: 6px; border-radius: 6px; background: #f8fafc; margin-bottom: 6px; font-size: 11px;">
        <div>
          <div style="color: #64748b; font-size: 10px;">Wind</div>
          <div style="font-weight: 600;">${escapeHtml(windMph)} mph</div>
        </div>
        <div>
          <div style="color: #64748b; font-size: 10px;">Rain</div>
          <div style="font-weight: 600;">${escapeHtml(rainInHr)} in/h</div>
        </div>
        <div>
          <div style="color: #64748b; font-size: 10px;">Snow</div>
          <div style="font-weight: 600;">${escapeHtml(snowInHr)} in/h</div>
        </div>
      </div>

      <div style="font-size: 11px; line-height: 1.4; color: #334155;">
        ${escapeHtml(props.reason || "")}
      </div>
    </div>
  `;
}

function createPinElement(letter, bgHex, label) {
  const wrapper = document.createElement("div");
  wrapper.title = label || "";
  wrapper.style.display = "flex";
  wrapper.style.flexDirection = "column";
  wrapper.style.alignItems = "center";
  wrapper.style.cursor = "pointer";

  const badge = document.createElement("div");
  badge.textContent = letter;
  badge.style.width = "26px";
  badge.style.height = "26px";
  badge.style.borderRadius = "9999px";
  badge.style.backgroundColor = bgHex;
  badge.style.color = "#ffffff";
  badge.style.fontWeight = "700";
  badge.style.fontSize = "12px";
  badge.style.display = "flex";
  badge.style.alignItems = "center";
  badge.style.justifyContent = "center";
  badge.style.border = "2.5px solid #ffffff";
  badge.style.boxShadow = "0 4px 10px rgba(15, 23, 42, 0.28)";

  wrapper.appendChild(badge);
  return wrapper;
}

export default function MapView({
  analysisResult,
  selectedRouteId,
  onSelectRoute,
  heatmapHour,
  showHeatmap,
  focusedCheckpoint,
  onCheckpointHoverOrClick,
}) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const mapLoadedRef = useRef(false);
  const popupRef = useRef(null);
  const pinnedCheckpointRef = useRef(null);
  const originMarkerRef = useRef(null);
  const destMarkerRef = useRef(null);

  const onSelectRouteRef = useRef(onSelectRoute);
  const onCheckpointSelectRef = useRef(onCheckpointHoverOrClick);

  useEffect(() => {
    onSelectRouteRef.current = onSelectRoute;
  }, [onSelectRoute]);

  useEffect(() => {
    onCheckpointSelectRef.current = onCheckpointHoverOrClick;
  }, [onCheckpointHoverOrClick]);

  const routes = useMemo(
    () => analysisResult?.routes || [],
    [analysisResult?.routes]
  );

  const selectedRoute = useMemo(() => {
    if (!routes.length) return null;
    return (
      routes.find((r) => r.route_id === selectedRouteId) || routes[0] || null
    );
  }, [routes, selectedRouteId]);

  const routesGeoJson = useMemo(() => {
    if (!routes.length) return EMPTY_FC;
    // Order unselected first, selected last so selected draws above in source order too.
    const sorted = [...routes].sort((a, b) => {
      const aSel = a.route_id === selectedRoute?.route_id ? 1 : 0;
      const bSel = b.route_id === selectedRoute?.route_id ? 1 : 0;
      return aSel - bSel;
    });
    return {
      type: "FeatureCollection",
      features: sorted.map((route) => {
        const isSelected = route.route_id === selectedRoute?.route_id;
        const maxRisk = getRouteMaxRisk(route);
        return {
          type: "Feature",
          geometry: route.geometry,
          properties: {
            route_id: route.route_id,
            name: route.name,
            summary: route.summary || "",
            is_selected: isSelected,
            max_risk_level: maxRisk,
            risk_color: getRiskColor(maxRisk),
          },
        };
      }),
    };
  }, [routes, selectedRoute]);

  const checkpointsGeoJson = useMemo(() => {
    const cps = selectedRoute?.checkpoints;
    if (!Array.isArray(cps) || cps.length === 0) return EMPTY_FC;
    return {
      type: "FeatureCollection",
      features: cps.map((cp) => ({
        type: "Feature",
        geometry: {
          type: "Point",
          coordinates: [cp.lon, cp.lat],
        },
        properties: {
          index: cp.index,
          lat: cp.lat,
          lon: cp.lon,
          distance_from_start_miles: cp.distance_from_start_miles,
          eta: cp.eta,
          risk_level: cp.risk?.level || "Low",
          risk_score: cp.risk?.score ?? 1,
          base_level: cp.risk?.base_level || "Low",
          load_escalated: Boolean(cp.risk?.load_escalated),
          dominant_factor: cp.risk?.dominant_factor || "none",
          reason: cp.risk?.reason || "",
          wind_mph: cp.weather?.wind_mph ?? 0,
          rain_in_hr: cp.weather?.rain_in_hr ?? 0,
          snow_in_hr: cp.weather?.snow_in_hr ?? 0,
        },
      })),
    };
  }, [selectedRoute]);

  // Precompute all 48 hourly heatmap GeoJSON frames once per analysis result.
  const precomputedFrames = useMemo(() => {
    const hours = analysisResult?.heatmap?.hours;
    if (!Array.isArray(hours) || hours.length === 0) return [];
    return hours.map((hourEntry) => ({
      type: "FeatureCollection",
      features: (hourEntry.points || []).map((pt) => ({
        type: "Feature",
        geometry: {
          type: "Point",
          coordinates: [pt.lon, pt.lat],
        },
        properties: {
          risk_score: pt.risk_score ?? 1,
          risk_level: pt.risk_level || "Low",
          wind_mph: pt.wind_mph ?? 0,
          rain_in_hr: pt.rain_in_hr ?? 0,
          snow_in_hr: pt.snow_in_hr ?? 0,
        },
      })),
    }));
  }, [analysisResult?.heatmap]);

  const latestRef = useRef({
    routesGeoJson,
    checkpointsGeoJson,
    precomputedFrames,
    heatmapHour,
    showHeatmap,
  });

  useEffect(() => {
    latestRef.current = {
      routesGeoJson,
      checkpointsGeoJson,
      precomputedFrames,
      heatmapHour,
      showHeatmap,
    };
  }, [
    routesGeoJson,
    checkpointsGeoJson,
    precomputedFrames,
    heatmapHour,
    showHeatmap,
  ]);

  // Initialize MapLibre GL map ONCE.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;

    const map = new MapLibreMap({
      container,
      style: BASEMAP_STYLE_URL,
      center: DEFAULT_CENTER,
      zoom: DEFAULT_ZOOM,
      attributionControl: true,
    });

    map.addControl(
      new NavigationControl({ showCompass: false }),
      "top-right"
    );

    const popup = new Popup({
      closeButton: true,
      closeOnClick: false,
      offset: 12,
      maxWidth: "300px",
    });

    popup.on("close", () => {
      pinnedCheckpointRef.current = null;
    });

    mapRef.current = map;
    popupRef.current = popup;

    map.on("load", () => {
      mapLoadedRef.current = true;
      const latest = latestRef.current;

      // 1. Heatmap source & layer (positioned BELOW routes & checkpoints)
      const initialFrame =
        latest.precomputedFrames[latest.heatmapHour] || EMPTY_FC;
      map.addSource("weather-heatmap", {
        type: "geojson",
        data: initialFrame,
      });

      map.addLayer({
        id: "weather-heatmap-layer",
        type: "heatmap",
        source: "weather-heatmap",
        layout: {
          visibility: latest.showHeatmap ? "visible" : "none",
        },
        paint: {
          "heatmap-weight": [
            "interpolate",
            ["linear"],
            ["coalesce", ["get", "risk_score"], 1],
            1,
            0.22,
            2,
            0.48,
            3,
            0.72,
            4,
            0.9,
            5,
            1.0,
          ],
          "heatmap-intensity": [
            "interpolate",
            ["linear"],
            ["zoom"],
            3,
            0.9,
            6,
            1.15,
            9,
            1.35,
          ],
          "heatmap-radius": [
            "interpolate",
            ["linear"],
            ["zoom"],
            3,
            28,
            5,
            44,
            7,
            60,
            9,
            78,
            11,
            96,
          ],
          "heatmap-color": [
            "interpolate",
            ["linear"],
            ["heatmap-density"],
            0,
            "rgba(16, 185, 129, 0)",
            0.16,
            "rgba(16, 185, 129, 0.34)",
            0.38,
            "rgba(245, 158, 11, 0.56)",
            0.62,
            "rgba(249, 115, 22, 0.76)",
            0.82,
            "rgba(239, 68, 68, 0.86)",
            1.0,
            "rgba(127, 29, 29, 0.94)",
          ],
          "heatmap-opacity": 0.68,
        },
      });

      // 2. Route polylines source & layers
      map.addSource("routes-source", {
        type: "geojson",
        data: latest.routesGeoJson || EMPTY_FC,
      });

      map.addLayer({
        id: "routes-unselected",
        type: "line",
        source: "routes-source",
        filter: ["!=", ["get", "is_selected"], true],
        layout: {
          "line-cap": "round",
          "line-join": "round",
        },
        paint: {
          "line-color": "#94a3b8",
          "line-width": ["interpolate", ["linear"], ["zoom"], 3, 3.2, 8, 5.2],
          "line-opacity": 0.75,
        },
      });

      map.addLayer({
        id: "routes-unselected-hit",
        type: "line",
        source: "routes-source",
        filter: ["!=", ["get", "is_selected"], true],
        layout: {
          "line-cap": "round",
          "line-join": "round",
        },
        paint: {
          "line-color": "#000000",
          "line-width": 16,
          "line-opacity": 0,
        },
      });

      map.addLayer({
        id: "routes-selected-casing",
        type: "line",
        source: "routes-source",
        filter: ["==", ["get", "is_selected"], true],
        layout: {
          "line-cap": "round",
          "line-join": "round",
        },
        paint: {
          "line-color": "#ffffff",
          "line-width": ["interpolate", ["linear"], ["zoom"], 3, 8.5, 8, 11.5],
          "line-opacity": 0.95,
        },
      });

      map.addLayer({
        id: "routes-selected",
        type: "line",
        source: "routes-source",
        filter: ["==", ["get", "is_selected"], true],
        layout: {
          "line-cap": "round",
          "line-join": "round",
        },
        paint: {
          "line-color": "#0284c7",
          "line-width": ["interpolate", ["linear"], ["zoom"], 3, 4.8, 8, 7],
          "line-opacity": 0.98,
        },
      });

      // 3. Checkpoints source & circle layer (topmost)
      map.addSource("checkpoints-source", {
        type: "geojson",
        data: latest.checkpointsGeoJson || EMPTY_FC,
      });

      map.addLayer({
        id: "checkpoints-layer",
        type: "circle",
        source: "checkpoints-source",
        paint: {
          "circle-color": [
            "match",
            ["get", "risk_level"],
            "Low",
            "#10b981",
            "Moderate",
            "#f59e0b",
            "High",
            "#f97316",
            "Severe",
            "#ef4444",
            "No Travel",
            "#7f1d1d",
            "#10b981",
          ],
          "circle-radius": [
            "interpolate",
            ["linear"],
            ["zoom"],
            3,
            ["match", ["get", "risk_level"], "Severe", 6.2, "No Travel", 6.8, 4.2],
            7,
            ["match", ["get", "risk_level"], "Severe", 8.5, "No Travel", 9.5, 6],
            11,
            ["match", ["get", "risk_level"], "Severe", 10.5, "No Travel", 11.5, 7.8],
          ],
          "circle-stroke-color": "#ffffff",
          "circle-stroke-width": 2,
          "circle-opacity": 0.96,
        },
      });

      // Interactions: Route selection on map click
      map.on("mouseenter", "routes-unselected-hit", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "routes-unselected-hit", () => {
        map.getCanvas().style.cursor = "";
      });
      map.on("click", "routes-unselected-hit", (e) => {
        const feature = e.features?.[0];
        const routeId = feature?.properties?.route_id;
        if (routeId && onSelectRouteRef.current) {
          onSelectRouteRef.current(routeId);
        }
      });

      // Interactions: Checkpoints hover + click popup
      map.on("mouseenter", "checkpoints-layer", (e) => {
        map.getCanvas().style.cursor = "pointer";
        const feature = e.features?.[0];
        if (!feature) return;
        const coords = feature.geometry.coordinates.slice();
        popup
          .setLngLat(coords)
          .setHTML(buildCheckpointPopupHtml(feature.properties))
          .addTo(map);
      });

      map.on("mousemove", "checkpoints-layer", (e) => {
        const feature = e.features?.[0];
        if (!feature) return;
        const coords = feature.geometry.coordinates.slice();
        popup
          .setLngLat(coords)
          .setHTML(buildCheckpointPopupHtml(feature.properties))
          .addTo(map);
      });

      map.on("mouseleave", "checkpoints-layer", () => {
        map.getCanvas().style.cursor = "";
        if (pinnedCheckpointRef.current === null) {
          popup.remove();
        }
      });

      map.on("click", "checkpoints-layer", (e) => {
        const feature = e.features?.[0];
        if (!feature) return;
        const coords = feature.geometry.coordinates.slice();
        const cpIndex = Number(feature.properties.index);
        pinnedCheckpointRef.current = cpIndex;
        popup
          .setLngLat(coords)
          .setHTML(buildCheckpointPopupHtml(feature.properties))
          .addTo(map);
        if (onCheckpointSelectRef.current) {
          onCheckpointSelectRef.current(cpIndex);
        }
      });

      map.on("click", (e) => {
        const hits = map.queryRenderedFeatures(e.point, {
          layers: ["checkpoints-layer"],
        });
        if (!hits.length && pinnedCheckpointRef.current !== null) {
          pinnedCheckpointRef.current = null;
          popup.remove();
        }
      });
    });

    const resizeObserver = new ResizeObserver(() => {
      map.resize();
    });
    resizeObserver.observe(container);

    return () => {
      resizeObserver.disconnect();
      originMarkerRef.current?.remove();
      destMarkerRef.current?.remove();
      popup.remove();
      mapLoadedRef.current = false;
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // 60fps Heatmap update: ONLY calls source.setData(precomputedFrames[heatmapHour])
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    const source = map.getSource("weather-heatmap");
    if (!source) return;
    const frame = precomputedFrames[heatmapHour] || EMPTY_FC;
    source.setData(frame);
  }, [precomputedFrames, heatmapHour]);

  // Toggle heatmap visibility cleanly
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    if (!map.getLayer("weather-heatmap-layer")) return;
    map.setLayoutProperty(
      "weather-heatmap-layer",
      "visibility",
      showHeatmap ? "visible" : "none"
    );
  }, [showHeatmap]);

  // Update 3 route polylines on route selection or new analysis
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    const source = map.getSource("routes-source");
    if (source) {
      source.setData(routesGeoJson);
    }
  }, [routesGeoJson]);

  // Update checkpoint dots when selected route changes
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapLoadedRef.current) return;
    const source = map.getSource("checkpoints-source");
    if (source) {
      source.setData(checkpointsGeoJson);
    }
    pinnedCheckpointRef.current = null;
    popupRef.current?.remove();
  }, [checkpointsGeoJson]);

  // Origin/Destination pins & fitBounds when new analysis results load
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    originMarkerRef.current?.remove();
    destMarkerRef.current?.remove();
    originMarkerRef.current = null;
    destMarkerRef.current = null;

    if (!analysisResult) return;

    if (analysisResult.origin) {
      const el = createPinElement("A", "#059669", analysisResult.origin.label);
      originMarkerRef.current = new Marker({ element: el })
        .setLngLat([analysisResult.origin.lon, analysisResult.origin.lat])
        .setPopup(
          new Popup({ offset: 14, closeButton: false }).setHTML(
            `<div style="font-size:12px;font-weight:600;color:#0f172a;">Origin: ${escapeHtml(analysisResult.origin.label)}</div>`
          )
        )
        .addTo(map);
    }

    if (analysisResult.destination) {
      const el = createPinElement(
        "B",
        "#e11d48",
        analysisResult.destination.label
      );
      destMarkerRef.current = new Marker({ element: el })
        .setLngLat([
          analysisResult.destination.lon,
          analysisResult.destination.lat,
        ])
        .setPopup(
          new Popup({ offset: 14, closeButton: false }).setHTML(
            `<div style="font-size:12px;font-weight:600;color:#0f172a;">Destination: ${escapeHtml(analysisResult.destination.label)}</div>`
          )
        )
        .addTo(map);
    }

    // Fit map bounds across all 3 routes with generous bottom clearance for HeatmapSlider
    const bounds = new LngLatBounds();
    let hasPoint = false;

    for (const route of analysisResult.routes || []) {
      const coords = route.geometry?.coordinates || [];
      for (const pt of coords) {
        bounds.extend([pt[0], pt[1]]);
        hasPoint = true;
      }
    }
    if (analysisResult.origin) {
      bounds.extend([analysisResult.origin.lon, analysisResult.origin.lat]);
      hasPoint = true;
    }
    if (analysisResult.destination) {
      bounds.extend([
        analysisResult.destination.lon,
        analysisResult.destination.lat,
      ]);
      hasPoint = true;
    }

    if (hasPoint) {
      map.fitBounds(bounds, {
        padding: { top: 72, bottom: 135, left: 48, right: 48 },
        duration: 750,
        maxZoom: 10.5,
      });
    }
  }, [analysisResult]);

  // Fly to checkpoint & open popup when clicked in CheckpointTimeline
  useEffect(() => {
    const map = mapRef.current;
    const popup = popupRef.current;
    const cp = focusedCheckpoint?.checkpoint;
    if (!map || !popup || !cp) return;

    pinnedCheckpointRef.current = cp.index;
    map.flyTo({
      center: [cp.lon, cp.lat],
      zoom: Math.max(map.getZoom(), 7.5),
      duration: 650,
    });

    popup
      .setLngLat([cp.lon, cp.lat])
      .setHTML(
        buildCheckpointPopupHtml({
          index: cp.index,
          distance_from_start_miles: cp.distance_from_start_miles,
          eta: cp.eta,
          risk_level: cp.risk?.level || "Low",
          base_level: cp.risk?.base_level || "Low",
          load_escalated: Boolean(cp.risk?.load_escalated),
          reason: cp.risk?.reason || "",
          wind_mph: cp.weather?.wind_mph ?? 0,
          rain_in_hr: cp.weather?.rain_in_hr ?? 0,
          snow_in_hr: cp.weather?.snow_in_hr ?? 0,
        })
      )
      .addTo(map);
  }, [focusedCheckpoint]);

  return (
    <div className="relative h-full w-full bg-slate-100">
      <div ref={containerRef} className="h-full w-full" />

      {/* Risk Legend Overlay */}
      <div className="pointer-events-none absolute top-3 left-3 z-10 max-w-[calc(100%-4rem)]">
        <RiskLegend />
      </div>

      {/* Empty-State Overlay prior to first analysis */}
      {!analysisResult ? (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-4 pt-16 sm:pt-4">
          <div className="max-w-sm rounded-2xl border border-slate-200/90 bg-white/92 px-6 py-5 text-center shadow-xl backdrop-blur-md">
            <div className="mx-auto mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-sky-50 text-sky-600">
              <Compass className="h-6 w-6" />
            </div>
            <h3 className="text-sm font-bold text-slate-900">
              Corridor Weather & Route Map
            </h3>
            <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
              Enter origin, destination, and load weight to analyze 3 routes.
            </p>
            <div className="mt-3 inline-flex items-center gap-1.5 rounded-full bg-slate-100 px-3 py-1 text-[11px] font-medium text-slate-600">
              <Route className="h-3.5 w-3.5 text-sky-600" />
              Includes 0–48h forecast heatmap playback
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
