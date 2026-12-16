# Weather-Aware Truck Routing

A full-stack freight dispatch and corridor risk-analysis console built with **Django + Django REST Framework** and **React + Vite + MapLibre GL JS**. Given an origin, destination, departure window, and cargo weight, the app evaluates up to **3 distinct driving corridors**, samples weather conditions along each route at predicted checkpoint ETAs, escalates wind risk for heavy loads, ranks corridors safety-first, and renders an interactive **0–48 hour corridor weather heatmap** at 60 fps.

---

## Live Links

| Service | URL | Notes |
| --- | --- | --- |
| **Live App (Vercel)** | `[https://spotter-truck-routing-frontend-plum.vercel.app/]` | React + Vite + MapLibre GL SPA |
| **Backend API Health (Render)** | `[https://spotter-truck-routing-ky71.onrender.com/api/health/]` | Should return `{"status": "ok"}` at `/api/health/` |
| **Loom Walkthrough** | `[https://www.loom.com/share/883ea431f89e4b789c06ec1fecdbdaa1]` | End-to-end architecture & UI demo |

> **Cold-Start Note:** The Django API is deployed on **Render's free tier**, which spins down after 15 minutes of inactivity. The very first request after idle may take **~30–50 seconds** while the container wakes up; the frontend includes a 60-second request timeout and displays a cold-start hint after 5 seconds.

---

## Architecture & Key Engineering Decisions

### 1. Modular Django Service Layer (`backend/routing/services/`)
Views stay thin (`routing/views.py`) and delegate validation/orchestration to dedicated, unit-tested services:
- **`geocoding.py` (Komoot Photon):** Forward geocoding with normalized place labels and 1-hour `LocMemCache` caching.
- **`routing_api.py` (OSRM 3-Route Guarantee):** Queries `router.project-osrm.org` with `alternatives=3&overview=full&geometries=geojson`. Nearly identical corridors are filtered via geometric deviation (`_is_nearly_identical`). When OSRM returns fewer than 3 distinct corridors, the service computes perpendicular midpoint detour waypoints (`DETOUR_PROBES`, starting at `±7%` and `±10%` perpendicular chord offsets) to guarantee up to 3 distinct candidate routes. Results are cached for 30 minutes.
- **`sampler.py` (Checkpoint Sampling & Voronoi Weighting):** Walks each GeoJSON `LineString` using Haversine arc length, normalizes to OSRM's authoritative total mileage, samples checkpoints at `10`, `25`, or `50`-mile intervals (plus origin and destination), computes per-checkpoint arrival ETAs, and assigns Voronoi `segment_miles` weights whose sum equals total route distance.
- **`weather.py` (Batched & Cached Open-Meteo Engine):** Rounds coordinates to 2 decimal places (`round_coord`), deduplicates coordinates across all 3 routes and the heatmap grid, checks `LocMemCache` (30-min TTL), and batches cache misses in chunks of up to **50 coordinates** (`MAX_BATCH_COORDS = 50`) per Open-Meteo request. Aligns each checkpoint ETA to the nearest UTC hour, clamps forecast ranges to `[today, +15d]`, combines `rain + showers`, and guards against Open-Meteo returning `snowfall` in `cm` instead of inches.
- **`risk_engine.py` & `ranker.py`:** Deterministic checkpoint hazard classification, load-weight wind escalation, Voronoi mileage aggregation (`miles_by_risk`), safety-first corridor ranking, and `all_routes_unsafe` safety overrides.
- **`heatmap.py` & `analyzer.py`:** Orchestrates route fetching, checkpoint weather scoring, ranking, and a `6×6` padded corridor grid across `48` hourly slices (`0–47h`).

### 2. Zero-Network 60 fps MapLibre Heatmap Scrubbing (`frontend/`)
- `POST /api/routes/analyze/` returns all 3 ranked corridors, checkpoint timelines, and all **48 hourly heatmap frames** (`heatmap.hours`) in a single response.
- [`MapView.jsx`](frontend/src/components/MapView.jsx) precomputes all 48 GeoJSON `FeatureCollection` frames once via `useMemo` when results load.
- Dragging [`HeatmapSlider.jsx`](frontend/src/components/HeatmapSlider.jsx) or running its 350 ms play loop only calls `map.getSource("weather-heatmap").setData(precomputedFrames[heatmapHour])` — incurring **zero API requests** and zero geometry rebuilds during scrubbing.

### 3. Single-Worker Threaded Deployment for Shared In-Memory Cache
- On Render's 512 MB free tier, `render.yaml` runs Gunicorn with `--workers 1 --threads 4 --timeout 120` so Django's `LocMemCache` is shared across all concurrent requests instead of fragmenting across separate worker processes.

---

## Risk & Load Rules Summary

### Weather Hazard Thresholds

| Risk Level | Score | Wind (`mph`) | Rain (`in/hr`) | Snow (`in/hr`) |
| --- | :---: | --- | --- | --- |
| **Low** | 1 | `< 25.0` | `< 0.10` | `< 0.5` |
| **Moderate** | 2 | `25.0 – < 35.0` | `0.10 – 0.25` | `0.5 – 1.0` |
| **High** | 3 | `35.0 – < 45.0` | `> 0.25 – 0.50` | `> 1.0 – 2.0` |
| **Severe** | 4 | `45.0 – < 55.0` | `> 0.50 – 1.00` | `> 2.0 – 3.0` |
| **No Travel** | 5 | `>= 55.0` | `> 1.00` | `> 3.0` |

Overall checkpoint risk takes the maximum severity across wind (after load rules), rain, and snow.

### Cargo Load Weight Wind Escalation
- **35.0 – < 45.0 mph wind (Base: High)** + **`load_weight_lbs > 40,000` lbs** → Escalates to **Severe** (Score 4)
- **45.0 – < 55.0 mph wind (Base: Severe)** + **`load_weight_lbs > 30,000` lbs** → Escalates to **No Travel** (Score 5)
- **`>= 55.0` mph wind** → Always **No Travel** (Score 5), regardless of cargo weight

### Route Recommendation Ranking Hierarchy
Candidate corridors are sorted ascending (lower wins) by:
1. **`has_no_travel`** (`False` preferred over `True`)
2. **`miles_by_risk["No Travel"]`** (fewest No Travel miles)
3. **`miles_by_risk["Severe"]`** (fewest Severe miles)
4. **`miles_by_risk["High"]`** (fewest High miles)
5. **`average_risk_score`** (lowest Voronoi mileage-weighted score)
6. **`duration_minutes`** (fastest travel time tiebreaker)

If **every** candidate corridor contains `No Travel` conditions, `all_routes_unsafe` is `true`, `recommended_route_id` is `null`, no route receives a `"Recommended"` badge, and the console displays a red **"No Travel"** safety banner advising dispatch to delay departure.

---

## Local Setup & Running Tests

### Backend (`backend/`)
```bash
cd backend

# Create and activate a virtual environment (Windows PowerShell: .\venv\Scripts\Activate.ps1)
python -m venv venv
source venv/bin/activate

pip install -r requirements.txt
cp .env.example .env

# Run Django system checks & test suite
python manage.py check
python manage.py test

# Start local API server (http://127.0.0.1:8000)
python manage.py runserver
```

### Frontend (`frontend/`)
```bash
cd frontend

npm install
cp .env.example .env

# Start Vite dev server (http://localhost:5173)
npm run dev

# Lint and build production bundle
npm run lint
npm run build
```

---

## Trade-offs & Next Steps

- **Redis Shared Cache:** Replace `LocMemCache` with Redis so multiple Gunicorn workers or autoscaled instances share route/weather caches cleanly without memory fragmentation.
- **Live NOAA / NWS Severe Weather Alerts:** Overlay polygon advisories (tornado warnings, winter storm warnings, ice/freezing rain watches) alongside Open-Meteo point forecasts.
- **Commercial Truck Routing:** Swap OSRM's generic passenger-vehicle `driving` profile for a truck-aware router enforcing bridge clearance heights, axle/gross weight limits, steep grades, and hazmat restrictions.
- **Historical Telemetry & Dispatch Persistence:** Store analyzed trips in PostgreSQL/PostGIS to audit dispatch decisions, track forecast drift over departure windows, and surface corridor reliability metrics.
