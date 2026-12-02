import { Circle } from "@phosphor-icons/react";
import { STATUS_DOT_SIZE_PX } from "../lib/constants";

/**
 * Small status pill used in the header (connection, Groq key, etc.).
 * @param {Object} props - The component props.
 * @param {string} [props.label] - An optional prefix label.
 * @param {string} props.value - The main text value of the pill.
 * @param {string} props.color - The CSS color string for the indicator dot.
 * @param {string} [props.testId] - The data-testid attribute.
 * @returns {JSX.Element}
 */
export default function StatusPill({ label, value, color, testId }) {
  return (
    <div className="flex items-center gap-2 text-xs font-mono" data-testid={testId}>
      {label && <span className="text-muted-ink">{label}</span>}
      <Circle size={STATUS_DOT_SIZE_PX} weight="fill" color={color} />
      <span className="text-secondary-ink">{value}</span>
    </div>
  );
}
