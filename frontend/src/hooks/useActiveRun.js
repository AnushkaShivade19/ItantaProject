import { useEffect, useRef, useState } from "react";
import { fetchRun } from "../lib/api";
import { MAX_LOG_LINES, RUN_POLL_INTERVAL_MS } from "../lib/constants";

const TERMINAL_STATES = new Set(["completed", "failed", "aborted"]);
const isTerminal = (status) => TERMINAL_STATES.has(status);

/**
 * Drives a setTimeout-based poll loop; stops when `shouldStop` returns true.
 * @param {string} runId - The ID of the run to poll.
 * @param {Function} fetcher - Function to fetch the data.
 * @param {Function} onData - Callback when data is fetched.
 * @param {Function} shouldStop - Predicate function to determine if polling should stop.
 * @param {number} intervalMs - Polling interval in milliseconds.
 * @returns {string|null} Polling error, if any.
 */
function usePolling(runId, fetcher, onData, shouldStop, intervalMs) {
  const timerRef = useRef(null);
  const mountedRef = useRef(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    mountedRef.current = true;
    const clearTimer = () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
    if (!runId) {
      return () => {
        mountedRef.current = false;
        clearTimer();
      };
    }
    const tick = async () => {
      try {
        const data = await fetcher(runId);
        if (!mountedRef.current) return;
        onData(data);
        // Terminal runs are polled slowly instead of not at all, so a
        // rollback + resume (FR-17) is picked up without a page reload.
        if (shouldStop(data)) {
          timerRef.current = setTimeout(tick, intervalMs * 8);
          return;
        }
      } catch (e) {
        if (mountedRef.current) setError(e?.message || String(e));
      }
      if (mountedRef.current) {
        timerRef.current = setTimeout(tick, intervalMs);
      }
    };
    tick();
    return () => {
      mountedRef.current = false;
      clearTimer();
    };
    // fetcher / onData / shouldStop are stable refs from caller scope.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  return error;
}

/**
 * Polls /api/runs/{runId} while the run is active. Stops once it reaches
 * a terminal state. Returns the latest run, events, and any error.
 * @param {string} runId - The ID of the active run.
 * @returns {Object} An object containing the current run data, events, and error.
 */
export function useActiveRun(runId) {
  const [run, setRun] = useState(null);
  const [events, setEvents] = useState([]);
  // Incremental polling: only events with id > lastEventId are requested,
  // served by the (run_id, id) index instead of re-sending the whole log.
  const lastEventIdRef = useRef(null);
  const runIdRef = useRef(runId);

  useEffect(() => {
    runIdRef.current = runId;
    setRun(null);
    setEvents([]);
    lastEventIdRef.current = null;
  }, [runId]);

  const fetcher = (id) => fetchRun(id, lastEventIdRef.current);
  const onData = (data) => {
    // Ignore late responses for a run that is no longer selected.
    if (data.run?.id && data.run.id !== runIdRef.current) return;
    setRun(data.run);
    const fresh = data.events || [];
    if (fresh.length > 0) {
      // Append only events newer than the last one held. Two overlapping polls
      // (React StrictMode mounts effects twice in development) would otherwise
      // add the same events twice and the conversation would repeat itself.
      setEvents((prev) => {
        const lastId = prev.length ? prev[prev.length - 1].id ?? -1 : -1;
        const newer = fresh.filter((e) => e.id == null || e.id > lastId);
        return newer.length ? [...prev, ...newer].slice(-MAX_LOG_LINES) : prev;
      });
    }
    if (data.last_event_id != null) {
      lastEventIdRef.current = Math.max(lastEventIdRef.current ?? -1, data.last_event_id);
    }
  };
  const shouldStop = (data) => isTerminal(data.run?.status);
  const error = usePolling(runId, fetcher, onData, shouldStop, RUN_POLL_INTERVAL_MS);

  return { run, events, error };
}
