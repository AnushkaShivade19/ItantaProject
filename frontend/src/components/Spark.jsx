import { useEffect, useState } from "react";

const FRAMES = ["·", "✢", "✳", "✶", "✻", "✽", "✻", "✶", "✳", "✢"];

/**
 * The in-progress glyph: cycles through a small set of stars, the way a
 * terminal agent shows it is thinking. Static for reduced-motion users.
 * @param {Object} props
 * @param {number} [props.size] - Font size in px.
 * @returns {JSX.Element}
 */
export default function Spark({ size = 14, className = "" }) {
  const [i, setI] = useState(4);
  useEffect(() => {
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return undefined;
    const t = setInterval(() => setI((n) => (n + 1) % FRAMES.length), 110);
    return () => clearInterval(t);
  }, []);
  return (
    <span className={`spark ${className}`} style={{ fontSize: size, width: size, height: size }} aria-hidden="true">
      {FRAMES[i]}
    </span>
  );
}
