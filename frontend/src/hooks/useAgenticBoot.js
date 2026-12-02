import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchHealth,
  fetchConfig,
  fetchPipeline,
  fetchAgents,
  fetchPhases,
} from "../lib/api";
import { HEALTH_REFRESH_INTERVAL_MS, MAX_LOG_LINES } from "../lib/constants";

/**
 * Generates a current timestamp string.
 * @returns {string} Formatted timestamp.
 */
const nowTs = () => new Date().toISOString().split("T")[1].replace("Z", "");

/**
 * Creates a structured log entry object.
 * @param {string} msg - Log message.
 * @param {string} level - Log level.
 * @param {string} agent - The source agent or component.
 * @returns {Object} Log entry.
 */
const makeLogEntry = (msg, level, agent) => ({
  id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
  ts: nowTs(),
  level,
  agent,
  msg,
});

/**
 * Appends a log entry to a list, capping the list size.
 * @param {Array} prev - Previous logs.
 * @param {Object} entry - New log entry.
 * @returns {Array} Capped array of logs.
 */
const appendCapped = (prev, entry) => {
  const next = [...prev, entry];
  return next.length > MAX_LOG_LINES ? next.slice(-MAX_LOG_LINES) : next;
};

/**
 * Fetches all necessary initialization data for the dashboard.
 * @returns {Promise<Object>} Aggregated dashboard payload.
 */
const loadDashboardData = () =>
  Promise.all([
    fetchHealth(),
    fetchConfig(),
    fetchPipeline(),
    fetchAgents(),
    fetchPhases(),
  ]).then(([health, config, pipeline, agents, phases]) => ({
    health,
    config,
    pipeline,
    agents,
    phases,
  }));

/**
 * Determines the skynet configuration log message.
 * @param {boolean} skynetOk - Whether skynet is configured.
 * @returns {Object} Log message and level.
 */
const skynetStatusLog = (skynetOk) => ({
  msg: skynetOk ? "skynet key configured" : "skynet key missing — add to backend/.env",
  level: skynetOk ? "success" : "warn",
});

/**
 * Runs the initial boot sequence to fetch system state.
 * @param {Object} mountedRef - Ref indicating if the component is mounted.
 * @param {Object} setters - React state setters.
 * @param {Function} addLog - Function to append logs.
 * @param {Function} setError - Function to set error state.
 */
const runBootSequence = async (mountedRef, setters, addLog, setError) => {
  try {
    const payload = await loadDashboardData();
    if (!mountedRef.current) return;
    setters.setHealth(payload.health);
    setters.setConfig(payload.config);
    setters.setPipeline(payload.pipeline);
    setters.setAgents(payload.agents);
    setters.setPhases(payload.phases);
    addLog(`health=${payload.health.status} v${payload.health.version}`, "success", "health");
    const g = skynetStatusLog(payload.health.groq_key_configured);
    addLog(g.msg, g.level, "skynet");
    addLog(
      `loaded ${payload.pipeline.length} agents · ${payload.phases.length} phases`,
      "info",
      "orchestrator"
    );
    addLog("scaffold ready", "running", "phase");
  } catch (e) {
    if (!mountedRef.current) return;
    setError(String(e));
    addLog(`bootstrap failed: ${e.message}`, "error", "ui");
  }
};

/**
 * Starts an interval to periodically refresh backend health status.
 * @param {Object} mountedRef - Ref indicating if the component is mounted.
 * @param {Function} setHealth - State setter for health data.
 * @returns {number} The interval ID.
 */
const startHealthPoller = (mountedRef, setHealth) => {
  const refresh = async () => {
    try {
      const h = await fetchHealth();
      if (mountedRef.current) setHealth(h);
    } catch (err) {
      if (process.env.NODE_ENV !== "production") {
        console.warn("[health-refresh] failed:", err?.message || err);
      }
    }
  };
  return setInterval(refresh, HEALTH_REFRESH_INTERVAL_MS);
};

/**
 * Boots the dashboard once, then polls health on a fixed interval.
 * Exposes a capped log buffer with a stable `addLog` reference.
 * @returns {Object} Dashboard state including health, config, and logs.
 */
export function useAgenticBoot() {
  const [health, setHealth] = useState(null);
  const [config, setConfig] = useState(null);
  const [pipeline, setPipeline] = useState([]);
  const [agents, setAgents] = useState([]);
  const [phases, setPhases] = useState([]);
  const [logs, setLogs] = useState([]);
  const [error, setError] = useState(null);
  const mountedRef = useRef(true);

  // addLog params (msg/level/agent) and module-level helpers (makeLogEntry,
  // appendCapped, MAX_LOG_LINES) are categorically not React deps.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const addLog = useCallback((msg, level = "info", agent = "system") => {
    setLogs((prev) => appendCapped(prev, makeLogEntry(msg, level, agent)));
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    addLog("bootstrapping dashboard ...", "info", "ui");
    const setters = { setHealth, setConfig, setPipeline, setAgents, setPhases };
    runBootSequence(mountedRef, setters, addLog, setError);
    const intervalId = startHealthPoller(mountedRef, setHealth);
    return () => {
      mountedRef.current = false;
      clearInterval(intervalId);
    };
  }, [addLog]);

  return { health, config, pipeline, agents, phases, logs, error, addLog };
}
