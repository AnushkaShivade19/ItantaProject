/**
 * The little worker that sits on whichever agent is busy: orange head,
 * blinking eyes, pulsing antenna, a gentle bob. Pure SVG + CSS.
 * @param {Object} props
 * @param {number} [props.size] - Pixel size.
 * @param {"work"|"wait"|"done"} [props.mood] - Waiting = amber, done = calm.
 * @returns {JSX.Element}
 */
export default function AgentBot({ size = 22, mood = "work" }) {
  const head = mood === "wait" ? "var(--state-warning)" : "var(--accent)";
  return (
    <svg className={`agent-bot agent-bot-${mood}`} width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <line x1="12" y1="2.6" x2="12" y2="6" stroke={head} strokeWidth="1.4" strokeLinecap="round" />
      <circle className="bot-antenna" cx="12" cy="2.4" r="1.6" fill={head} />
      <rect x="3.5" y="6" width="17" height="14" rx="5" fill={head} />
      <rect x="6" y="9" width="12" height="7.5" rx="3.2" fill="#1a0f0b" />
      <g className="bot-eyes">
        <rect x="8.4" y="11" width="2.2" height="3.4" rx="1.1" fill="#ffd9c7" />
        <rect x="13.4" y="11" width="2.2" height="3.4" rx="1.1" fill="#ffd9c7" />
      </g>
      <rect x="1.6" y="11" width="1.9" height="4" rx=".9" fill={head} opacity=".7" />
      <rect x="20.5" y="11" width="1.9" height="4" rx=".9" fill={head} opacity=".7" />
    </svg>
  );
}
