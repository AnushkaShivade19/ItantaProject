import { useEffect, useState } from "react";

const QUERY = "(max-width: 767px)";

/**
 * True on phone-sized screens. Re-evaluates when the window is resized or
 * the device rotates.
 * @returns {boolean}
 */
export function useIsMobile() {
  const [mobile, setMobile] = useState(() => typeof window !== "undefined" && window.matchMedia?.(QUERY).matches);
  useEffect(() => {
    const mq = window.matchMedia?.(QUERY);
    if (!mq) return undefined;
    const on = () => setMobile(mq.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return !!mobile;
}
