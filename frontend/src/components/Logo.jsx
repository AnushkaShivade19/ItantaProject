/**
 * Skynet mark: terracotta tile with a cream eight-point spark.
 * The spark turns slowly while agents are working (`live`).
 * @param {Object} props
 * @param {number} [props.size]
 * @param {boolean} [props.live]
 * @returns {JSX.Element}
 */
export default function Logo({ size = 28, live = false }) {
  const rays = [0, 45, 90, 135];
  return (
    <svg className="logo-mark" data-live={live} width={size} height={size} viewBox="0 0 32 32" role="img" aria-label="Skynet">
      <defs>
        <linearGradient id="logo-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#e5916f" />
          <stop offset="1" stopColor="#c2603d" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="8" fill="url(#logo-g)" />
      <rect x=".5" y=".5" width="31" height="31" rx="7.5" fill="none" stroke="rgba(255,255,255,.18)" />
      <g className="logo-spark" style={{ transformOrigin: "16px 16px" }}>
        {rays.map((r) => (
          <rect key={r} x="14.9" y="6.5" width="2.2" height="19" rx="1.1" fill="#fff4ec" transform={`rotate(${r} 16 16)`} />
        ))}
        <circle cx="16" cy="16" r="2.6" fill="#c2603d" />
      </g>
    </svg>
  );
}
