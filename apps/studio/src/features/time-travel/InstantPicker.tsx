import { useEffect, useRef, useState } from "react";
import type { TurnMarker } from "@/features/chat/turnMarkers";
import { cn } from "@/lib/utils";
import {
  FUTURE_INSTANT_MESSAGE,
  formatLocalInstant,
  parseLocalDateTimeInput,
  sliderBounds,
  toLocalDateTimeInput,
} from "./timeInstant";

const SLIDER_DEBOUNCE_MS = 250;

export interface InstantPickerProps {
  markers: TurnMarker[];
  instant: Date | null;
  now: Date;
  invalid: boolean;
  onChange: (next: Date | null) => void;
}

export function InstantPicker({
  markers,
  instant,
  now,
  invalid,
  onChange,
}: InstantPickerProps) {
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);
  const [draftSliderMs, setDraftSliderMs] = useState<number | null>(null);
  const draggingRef = useRef(false);
  const draftMsRef = useRef<number | null>(null);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current);
      }
    };
  }, []);

  function cancelPendingSliderCommit() {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    draggingRef.current = false;
    draftMsRef.current = null;
    setDraftSliderMs(null);
  }

  function commitDraftSlider() {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    const pending = draftMsRef.current;
    draggingRef.current = false;
    draftMsRef.current = null;
    setDraftSliderMs(null);
    if (pending !== null) {
      onChange(new Date(pending));
    }
  }

  function handleSliderChange(nextMs: number) {
    draftMsRef.current = nextMs;
    setDraftSliderMs(nextMs);
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    if (!draggingRef.current) {
      debounceTimerRef.current = setTimeout(() => {
        commitDraftSlider();
      }, SLIDER_DEBOUNCE_MS);
    }
  }

  const hasMarkers = markers.length > 0;
  const bounds = sliderBounds(markers, now);
  const span = Math.max(bounds.max - bounds.min, 1);

  const committedSliderValue =
    instant !== null
      ? Math.min(bounds.max, Math.max(bounds.min, instant.getTime()))
      : bounds.max;
  const sliderValue = draftSliderMs ?? committedSliderValue;
  const displayInstant =
    draftSliderMs !== null ? new Date(draftSliderMs) : instant;

  const hoveredMarker = hoveredIndex !== null ? markers[hoveredIndex] : null;

  function handleDateInputChange(raw: string) {
    cancelPendingSliderCommit();
    if (!raw.trim()) {
      onChange(null);
      return;
    }
    const parsed = parseLocalDateTimeInput(raw);
    if (parsed) {
      onChange(parsed);
    }
  }

  return (
    <div className="space-y-4 rounded-lg border border-border bg-card p-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-1.5">
          <label
            htmlFor="time-travel-instant"
            className="block text-sm font-medium text-foreground"
          >
            Instant (local time)
          </label>
          <input
            id="time-travel-instant"
            type="datetime-local"
            step={1}
            value={displayInstant ? toLocalDateTimeInput(displayInstant) : ""}
            onChange={(event) => handleDateInputChange(event.target.value)}
            aria-invalid={invalid}
            aria-describedby={invalid ? "time-travel-instant-error" : undefined}
            className={cn(
              "rounded-lg border border-input bg-background px-3 py-1.5 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              invalid && "border-destructive",
            )}
          />
        </div>

        {displayInstant && !invalid ? (
          <p className="text-xs text-muted-foreground">
            Selected:{" "}
            <span className="font-medium text-foreground">
              {formatLocalInstant(displayInstant)}
            </span>
          </p>
        ) : null}
      </div>

      {invalid ? (
        <p
          id="time-travel-instant-error"
          role="alert"
          className="text-sm font-medium text-destructive"
        >
          {FUTURE_INSTANT_MESSAGE}
        </p>
      ) : null}

      {hasMarkers ? (
        <div className="space-y-2 pt-1">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>Timeline scrubber</span>
            <span>{markers.length} turn markers</span>
          </div>

          <input
            type="range"
            aria-label="Timeline scrubber"
            min={bounds.min}
            max={bounds.max}
            step={1000}
            value={sliderValue}
            onPointerDown={() => {
              draggingRef.current = true;
            }}
            onChange={(event) => handleSliderChange(Number(event.target.value))}
            onPointerUp={commitDraftSlider}
            onPointerCancel={commitDraftSlider}
            onMouseUp={commitDraftSlider}
            onTouchEnd={commitDraftSlider}
            onKeyUp={commitDraftSlider}
            onBlur={commitDraftSlider}
            className="w-full cursor-pointer accent-primary"
          />

          <div
            className="relative h-6 w-full"
            aria-label="Conversation turn markers"
          >
            {markers.map((marker, index) => {
              const timestamp = Date.parse(marker.at);
              const pct = Math.min(
                100,
                Math.max(0, ((timestamp - bounds.min) / span) * 100),
              );
              const active =
                displayInstant !== null &&
                Math.abs(displayInstant.getTime() - timestamp) < 1000;

              return (
                <button
                  key={`${marker.at}-${index}`}
                  type="button"
                  data-testid="marker-tick"
                  title={marker.text}
                  aria-label={`Jump to turn: ${marker.text}`}
                  style={{ left: `${pct}%` }}
                  onClick={() => {
                    cancelPendingSliderCommit();
                    onChange(new Date(timestamp));
                  }}
                  onMouseEnter={() => setHoveredIndex(index)}
                  onMouseLeave={() =>
                    setHoveredIndex((current) =>
                      current === index ? null : current,
                    )
                  }
                  onFocus={() => setHoveredIndex(index)}
                  onBlur={() =>
                    setHoveredIndex((current) =>
                      current === index ? null : current,
                    )
                  }
                  className={cn(
                    "absolute top-1/2 flex size-5 -translate-x-1/2 -translate-y-1/2 cursor-pointer items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn(
                      "block rounded-full transition-transform",
                      active
                        ? "size-3 bg-primary"
                        : "size-2 bg-muted-foreground/70 hover:scale-125 hover:bg-foreground",
                    )}
                  />
                </button>
              );
            })}
          </div>

          {hoveredMarker ? (
            <div
              role="tooltip"
              className="flex flex-wrap items-baseline justify-between gap-2 rounded-md border border-border bg-muted/60 px-3 py-1.5 text-xs"
            >
              <span dir="auto" className="font-medium text-foreground">
                {hoveredMarker.text}
              </span>
              <span className="text-muted-foreground">
                {formatLocalInstant(hoveredMarker.at)}
              </span>
            </div>
          ) : null}

          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>{formatLocalInstant(new Date(bounds.min))}</span>
            <span>Now ({formatLocalInstant(new Date(bounds.max))})</span>
          </div>
        </div>
      ) : null}
    </div>
  );
}
