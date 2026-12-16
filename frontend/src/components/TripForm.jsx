import { useEffect, useId, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowUpDown,
  CalendarClock,
  CheckCircle2,
  Loader2,
  MapPin,
  Navigation,
  Route,
  Scale,
  X,
} from "lucide-react";
import { geocodeLocations } from "../api/client";
import {
  getNextRoundedHourLocalValue,
  localInputToUtcIso,
} from "../utils/riskStyles";

const DEMO_PRESETS = [
  {
    id: "chi-den",
    label: "Chicago → Denver",
    origin: {
      label: "Chicago, Illinois, United States",
      lat: 41.8781,
      lon: -87.6298,
    },
    destination: {
      label: "Denver, Colorado, United States",
      lat: 39.7392,
      lon: -104.9903,
    },
  },
  {
    id: "sea-slc",
    label: "Seattle → Salt Lake",
    origin: {
      label: "Seattle, Washington, United States",
      lat: 47.6062,
      lon: -122.3321,
    },
    destination: {
      label: "Salt Lake City, Utah, United States",
      lat: 40.7608,
      lon: -111.891,
    },
  },
  {
    id: "dal-msp",
    label: "Dallas → Minneapolis",
    origin: {
      label: "Dallas, Texas, United States",
      lat: 32.7767,
      lon: -96.797,
    },
    destination: {
      label: "Minneapolis, Minnesota, United States",
      lat: 44.9778,
      lon: -93.265,
    },
  },
];

const WEIGHT_PRESETS = [
  { label: "20,000 lb", value: 20000 },
  { label: "35,000 lb", value: 35000 },
  { label: "45,000 lb", value: 45000 },
];

const SAMPLE_INTERVALS = [10, 25, 50];

function LocationAutocompleteField({
  label,
  placeholder,
  value,
  coords,
  onChangeText,
  onSelectSuggestion,
  onClear,
  iconType,
}) {
  const inputId = useId();
  const [suggestions, setSuggestions] = useState([]);
  const [isOpen, setIsOpen] = useState(false);
  const [isSearching, setIsSearching] = useState(false);
  const [hasSearched, setHasSearched] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const containerRef = useRef(null);
  const skipSearchValueRef = useRef(null);

  useEffect(() => {
    const trimmed = value.trim();
    if (skipSearchValueRef.current === trimmed) {
      skipSearchValueRef.current = null;
      return;
    }
    if (coords && coords.label === value) {
      return;
    }
    if (trimmed.length < 2) {
      return;
    }

    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setIsSearching(true);
      try {
        const results = await geocodeLocations(trimmed, controller.signal);
        setSuggestions(results);
        setHasSearched(true);
        setIsOpen(true);
        setActiveIndex(-1);
      } catch (err) {
        if (err?.name !== "AbortError") {
          setSuggestions([]);
          setHasSearched(false);
          setIsOpen(false);
        }
      } finally {
        if (!controller.signal.aborted) {
          setIsSearching(false);
        }
      }
    }, 300);

    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [value, coords]);

  useEffect(() => {
    function handleClickOutside(event) {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target)
      ) {
        setIsOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  function handleInputChange(nextText) {
    onChangeText(nextText);
    if (nextText.trim().length < 2) {
      setSuggestions([]);
      setIsOpen(false);
      setIsSearching(false);
      setHasSearched(false);
      setActiveIndex(-1);
    }
  }

  function handleClearInput() {
    onClear();
    setSuggestions([]);
    setIsOpen(false);
    setIsSearching(false);
    setHasSearched(false);
    setActiveIndex(-1);
  }

  function handleSelect(item) {
    skipSearchValueRef.current = item.label.trim();
    onSelectSuggestion(item);
    setSuggestions([]);
    setIsOpen(false);
    setHasSearched(false);
    setActiveIndex(-1);
  }

  function handleKeyDown(event) {
    if (!isOpen || suggestions.length === 0) {
      if (event.key === "Escape") {
        setIsOpen(false);
      }
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((prev) => (prev + 1) % suggestions.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((prev) =>
        prev <= 0 ? suggestions.length - 1 : prev - 1
      );
    } else if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      handleSelect(suggestions[activeIndex]);
    } else if (event.key === "Escape") {
      setIsOpen(false);
    }
  }

  return (
    <div ref={containerRef} className="relative">
      <div className="mb-1 flex items-center justify-between">
        <label
          htmlFor={inputId}
          className="text-xs font-semibold uppercase tracking-wide text-slate-600"
        >
          {label}
        </label>
        {coords ? (
          <span
            className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700"
            title={`${coords.lat.toFixed(4)}, ${coords.lon.toFixed(4)}`}
          >
            <CheckCircle2 className="h-3 w-3" />
            Pinned
          </span>
        ) : null}
      </div>

      <div className="relative">
        <span className="pointer-events-none absolute inset-y-0 left-0 flex items-center pl-2.5 text-slate-400">
          {iconType === "origin" ? (
            <Navigation className="h-4 w-4 text-emerald-600" />
          ) : (
            <MapPin className="h-4 w-4 text-rose-600" />
          )}
        </span>

        <input
          id={inputId}
          type="text"
          value={value}
          onChange={(e) => handleInputChange(e.target.value)}
          onFocus={() => {
            if (!coords && suggestions.length > 0) setIsOpen(true);
          }}
          onKeyDown={handleKeyDown}
          placeholder={placeholder}
          autoComplete="off"
          className="w-full rounded-lg border border-slate-200 bg-white py-2 pr-8 pl-8 text-sm text-slate-900 shadow-2xs transition placeholder:text-slate-400 focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 focus:outline-none"
        />

        <span className="absolute inset-y-0 right-0 flex items-center pr-2">
          {isSearching ? (
            <Loader2 className="h-4 w-4 animate-spin text-slate-400" />
          ) : value ? (
            <button
              type="button"
              onClick={handleClearInput}
              aria-label={`Clear ${label}`}
              className="rounded p-0.5 text-slate-400 transition hover:bg-slate-100 hover:text-slate-600"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          ) : null}
        </span>
      </div>

      {!coords && isOpen && (suggestions.length > 0 || hasSearched) ? (
        <div className="absolute z-30 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-slate-200 bg-white py-1 shadow-lg">
          {suggestions.length > 0 ? (
            suggestions.map((item, idx) => (
              <button
                key={`${item.label}-${item.lat}-${item.lon}-${idx}`}
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault();
                  handleSelect(item);
                }}
                className={`flex w-full items-start justify-between gap-2 px-3 py-2 text-left text-xs transition ${
                  idx === activeIndex
                    ? "bg-sky-50 text-sky-900"
                    : "text-slate-700 hover:bg-slate-50"
                }`}
              >
                <span className="font-medium leading-snug">{item.label}</span>
                <span className="shrink-0 font-mono text-[10px] text-slate-400">
                  {item.lat.toFixed(2)}, {item.lon.toFixed(2)}
                </span>
              </button>
            ))
          ) : (
            <div className="px-3 py-2 text-xs text-slate-500">
              No autocomplete matches — submit text to geocode directly.
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

export default function TripForm({
  onAnalyze,
  isLoading,
  showColdStartHint = false,
  errorMessage,
  onDismissError,
}) {
  const [originText, setOriginText] = useState("");
  const [originCoords, setOriginCoords] = useState(null);
  const [destText, setDestText] = useState("");
  const [destCoords, setDestCoords] = useState(null);
  const [departureLocal, setDepartureLocal] = useState(() =>
    getNextRoundedHourLocalValue()
  );
  const [loadWeight, setLoadWeight] = useState("35000");
  const [sampleInterval, setSampleInterval] = useState(25);
  const [localValidationError, setLocalValidationError] = useState(null);

  const weightNumeric = Number(loadWeight);
  const activeWeightPreset = Number.isFinite(weightNumeric)
    ? weightNumeric
    : null;

  function applyPreset(preset) {
    setOriginText(preset.origin.label);
    setOriginCoords(preset.origin);
    setDestText(preset.destination.label);
    setDestCoords(preset.destination);
    setLocalValidationError(null);
    if (onDismissError) onDismissError();
  }

  function handleSwapLocations() {
    setOriginText(destText);
    setOriginCoords(destCoords);
    setDestText(originText);
    setDestCoords(originCoords);
  }

  function handleSubmit(event) {
    event.preventDefault();
    setLocalValidationError(null);

    const trimmedOrigin = originText.trim();
    const trimmedDest = destText.trim();

    if (!trimmedOrigin && !originCoords) {
      setLocalValidationError("Please enter an origin city or address.");
      return;
    }
    if (!trimmedDest && !destCoords) {
      setLocalValidationError("Please enter a destination city or address.");
      return;
    }

    const numericWeight = Number(loadWeight);
    if (
      loadWeight === "" ||
      !Number.isFinite(numericWeight) ||
      numericWeight < 0 ||
      numericWeight > 120000
    ) {
      setLocalValidationError(
        "Load weight must be between 0 and 120,000 lbs."
      );
      return;
    }

    if (!departureLocal) {
      setLocalValidationError("Please choose a departure date and time.");
      return;
    }

    const parsedDeparture = new Date(departureLocal);
    if (Number.isNaN(parsedDeparture.getTime())) {
      setLocalValidationError("Please enter a valid departure date and time.");
      return;
    }

    const maxForecastTimeMs = Date.now() + 15 * 24 * 60 * 60 * 1000;
    if (parsedDeparture.getTime() > maxForecastTimeMs) {
      setLocalValidationError(
        "Departure date is out of range — weather forecasts are only available up to 15 days ahead."
      );
      return;
    }

    const payload = {
      origin: trimmedOrigin,
      destination: trimmedDest,
      departure_time: localInputToUtcIso(departureLocal),
      load_weight_lbs: numericWeight,
      sample_interval_miles: sampleInterval,
    };

    if (originCoords) {
      payload.origin_coords = {
        lat: originCoords.lat,
        lon: originCoords.lon,
        label: originCoords.label || trimmedOrigin,
      };
    }
    if (destCoords) {
      payload.destination_coords = {
        lat: destCoords.lat,
        lon: destCoords.lon,
        label: destCoords.label || trimmedDest,
      };
    }

    onAnalyze(payload);
  }

  const displayError = localValidationError || errorMessage;

  return (
    <form
      onSubmit={handleSubmit}
      className="space-y-3.5 rounded-xl border border-slate-200 bg-white p-4 shadow-xs"
    >
      {/* Quick Demo Presets */}
      <div>
        <div className="mb-1.5 flex items-center justify-between">
          <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
            Quick Corridors
          </span>
          <button
            type="button"
            onClick={handleSwapLocations}
            disabled={!originText && !destText}
            title="Swap origin and destination"
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-slate-500 transition hover:bg-slate-100 hover:text-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ArrowUpDown className="h-3 w-3" />
            Swap
          </button>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {DEMO_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              onClick={() => applyPreset(preset)}
              className="rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 transition hover:border-sky-300 hover:bg-sky-50 hover:text-sky-800"
            >
              {preset.label}
            </button>
          ))}
        </div>
      </div>

      {/* Origin & Destination */}
      <div className="space-y-2.5">
        <LocationAutocompleteField
          label="Origin"
          placeholder="City, state, or hub (e.g., Chicago, IL)"
          value={originText}
          coords={originCoords}
          iconType="origin"
          onChangeText={(text) => {
            setOriginText(text);
            setOriginCoords(null);
            setLocalValidationError(null);
          }}
          onSelectSuggestion={(item) => {
            setOriginText(item.label);
            setOriginCoords(item);
            setLocalValidationError(null);
          }}
          onClear={() => {
            setOriginText("");
            setOriginCoords(null);
          }}
        />

        <LocationAutocompleteField
          label="Destination"
          placeholder="City, state, or hub (e.g., Denver, CO)"
          value={destText}
          coords={destCoords}
          iconType="destination"
          onChangeText={(text) => {
            setDestText(text);
            setDestCoords(null);
            setLocalValidationError(null);
          }}
          onSelectSuggestion={(item) => {
            setDestText(item.label);
            setDestCoords(item);
            setLocalValidationError(null);
          }}
          onClear={() => {
            setDestText("");
            setDestCoords(null);
          }}
        />
      </div>

      {/* Departure Time */}
      <div>
        <label
          htmlFor="departure-time-input"
          className="mb-1 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-600"
        >
          <CalendarClock className="h-3.5 w-3.5 text-slate-400" />
          Departure (Local)
        </label>
        <input
          id="departure-time-input"
          type="datetime-local"
          value={departureLocal}
          onChange={(e) => {
            setDepartureLocal(e.target.value);
            setLocalValidationError(null);
          }}
          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 shadow-2xs transition focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 focus:outline-none"
        />
      </div>

      {/* Load Weight */}
      <div>
        <div className="mb-1 flex flex-wrap items-center justify-between gap-1.5">
          <label
            htmlFor="load-weight-input"
            className="flex items-center gap-1.5 whitespace-nowrap text-xs font-semibold uppercase tracking-wide text-slate-600"
          >
            <Scale className="h-3.5 w-3.5 text-slate-400" />
            Load Weight (lbs)
          </label>
          <div className="flex shrink-0 gap-1">
            {WEIGHT_PRESETS.map((preset) => {
              const isSelected = activeWeightPreset === preset.value;
              return (
                <button
                  key={preset.value}
                  type="button"
                  onClick={() => {
                    setLoadWeight(String(preset.value));
                    setLocalValidationError(null);
                  }}
                  className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium transition ${
                    isSelected
                      ? "bg-slate-900 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
        </div>
        <input
          id="load-weight-input"
          type="number"
          min={0}
          max={120000}
          step={500}
          value={loadWeight}
          onChange={(e) => {
            setLoadWeight(e.target.value);
            setLocalValidationError(null);
          }}
          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 shadow-2xs transition focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 focus:outline-none"
        />
        <p className="mt-1 text-[11px] text-slate-500">
          Wind risk escalates at{" "}
          <span className="font-medium text-slate-700">&gt;30k lb</span> (45+ mph)
          and <span className="font-medium text-slate-700">&gt;40k lb</span> (35+
          mph).
        </p>
      </div>

      {/* Sampling Interval */}
      <div>
        <span className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-600">
          Checkpoint Spacing
        </span>
        <div className="grid grid-cols-3 rounded-lg bg-slate-100 p-1">
          {SAMPLE_INTERVALS.map((miles) => {
            const active = sampleInterval === miles;
            return (
              <button
                key={miles}
                type="button"
                onClick={() => setSampleInterval(miles)}
                className={`rounded-md py-1.5 text-xs font-semibold transition ${
                  active
                    ? "bg-white text-slate-900 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {miles} mi
              </button>
            );
          })}
        </div>
      </div>

      {/* Inline Error Banner */}
      {displayError ? (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
          <span className="flex-1 leading-relaxed">{displayError}</span>
          {errorMessage && !localValidationError && onDismissError ? (
            <button
              type="button"
              onClick={onDismissError}
              aria-label="Dismiss error"
              className="rounded p-0.5 text-red-500 hover:bg-red-100 hover:text-red-700"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          ) : null}
        </div>
      ) : null}

      {/* Submit */}
      <div className="space-y-2">
        <button
          type="submit"
          disabled={isLoading}
          className="flex w-full items-center justify-center gap-2 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white shadow-xs transition hover:bg-slate-800 focus:ring-2 focus:ring-slate-900/20 focus:outline-none disabled:cursor-not-allowed disabled:bg-slate-400"
        >
          {isLoading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              Analyzing 3 Corridors & Weather…
            </>
          ) : (
            <>
              <Route className="h-4 w-4" />
              Analyze Routes
            </>
          )}
        </button>

        {isLoading && showColdStartHint ? (
          <p
            role="status"
            aria-live="polite"
            className="text-center text-[11px] leading-snug text-slate-500"
          >
            Waking up free-tier backend server — first request may take ~30s...
          </p>
        ) : null}
      </div>
    </form>
  );
}
