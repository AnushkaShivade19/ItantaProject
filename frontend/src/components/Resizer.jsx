import { useCallback, useEffect, useRef, useState } from "react";

const read = (k) => { try { return window.localStorage.getItem(k); } catch { return null; } };
const write = (k, v) => { try { window.localStorage.setItem(k, String(v)); } catch { /* ignore */ } };

/**
 * A remembered column width.
 * @param {string} key - localStorage key.
 * @param {number} def - Default width (px).
 * @param {number} min
 * @param {number} max
 * @returns {[number, Function, number]} width, setter, default
 */
export function useWidth(key, def, min, max) {
  const [w, setW] = useState(() => {
    const v = Number(read(key));
    return v >= min && v <= max ? v : def;
  });
  const set = useCallback((v) => setW(Math.round(Math.min(max, Math.max(min, v)))), [min, max]);
  useEffect(() => { write(key, w); }, [key, w]);
  return [w, set, def];
}

/**
 * Drag handle between two columns. `side="left"` grows the column on its
 * left when dragged right; `side="right"` grows the column on its right when
 * dragged left. Double-click restores the default. Arrow keys nudge by 16 px.
 */
export default function Resizer({ width, onChange, def, side = "left", className = "", label }) {
  const start = useRef(null);
  const [drag, setDrag] = useState(false);

  const onDown = (e) => {
    e.preventDefault();
    start.current = { x: e.clientX, w: width };
    setDrag(true);
    try { e.currentTarget.setPointerCapture?.(e.pointerId); } catch { /* synthetic or lost pointer */ }
    document.body.classList.add("is-resizing");
  };
  const onMove = (e) => {
    if (!start.current) return;
    const dx = e.clientX - start.current.x;
    onChange(start.current.w + (side === "left" ? dx : -dx));
  };
  const onUp = () => {
    start.current = null;
    setDrag(false);
    document.body.classList.remove("is-resizing");
  };

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={width}
      tabIndex={0}
      className={`resizer ${className}`}
      data-dragging={drag}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={onUp}
      onDoubleClick={() => onChange(def)}
      onKeyDown={(e) => {
        if (e.key === "ArrowLeft") onChange(width + (side === "left" ? -16 : 16));
        if (e.key === "ArrowRight") onChange(width + (side === "left" ? 16 : -16));
      }}
    />
  );
}
