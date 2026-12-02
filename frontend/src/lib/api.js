import axios from "axios";
import { API_TIMEOUT_MS } from "./constants";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL || "";
export const API = `${BACKEND_URL}/api`;

export const api = axios.create({
  baseURL: API,
  headers: { "Content-Type": "application/json" },
  timeout: API_TIMEOUT_MS,
});

api.interceptors.response.use((response) => {
  if (typeof response.data === 'string' && response.data.trim().startsWith('<')) {
    throw new Error("API returned HTML instead of JSON. Is the backend URL configured correctly?");
  }
  return response;
});

// ---- read ----

/**
 * Fetches the backend health status.
 * @returns {Promise<Object>} Health data.
 */
export const fetchHealth = () => api.get("/health").then((r) => r.data);

/**
 * Fetches the global configuration.
 * @returns {Promise<Object>} Configuration data.
 */
export const fetchConfig = () => api.get("/config").then((r) => r.data);

/**
 * Fetches the static pipeline definition.
 * @returns {Promise<Array>} Pipeline node definitions.
 */
export const fetchPipeline = () => api.get("/pipeline").then((r) => r.data);

/**
 * Fetches the registered agents.
 * @returns {Promise<Array>} Agent definitions.
 */
export const fetchAgents = () => api.get("/agents").then((r) => r.data);

/**
 * Fetches the distinct phases of the pipeline.
 * @returns {Promise<Array>} Phase definitions.
 */
export const fetchPhases = () => api.get("/phases").then((r) => r.data);

/**
 * Fetches a list of all historical runs.
 * @returns {Promise<Array>} List of runs.
 */
export const fetchRuns = () => api.get("/runs").then((r) => r.data);

/**
 * Fetches details and events for a specific run.
 * @param {string} runId - The run ID.
 * @param {string} [since] - Optional timestamp to fetch events after.
 * @returns {Promise<Object>} The run data and its events.
 */
export const fetchRun = (runId, afterId = null) => {
  const params = afterId != null ? { after_id: afterId } : {};
  return api.get(`/runs/${runId}`, { params }).then((r) => r.data);
};

/**
 * Cross-run statistics (pass rates, LLM usage per agent, guardrail hits).
 * @returns {Promise<Object>} Analytics payload.
 */
export const fetchAnalytics = () => api.get("/analytics").then((r) => r.data);

// ---- write ----

/**
 * Creates a new pipeline run with the given specification.
 * @param {string} specInput - The natural language specification.
 * @returns {Promise<Object>} The created run data.
 */
export const createRun = (specInput) =>
  api.post("/runs", { spec_input: specInput }).then((r) => r.data);

/**
 * Starts execution of an existing run.
 * @param {string} runId - The run ID to start.
 * @returns {Promise<Object>} The updated run data.
 */
export const startRun = (runId) =>
  api.post(`/runs/${runId}/start`).then((r) => r.data);

/**
 * Submits clarification answers to resume a suspended run.
 * @param {string} runId - The run ID.
 * @param {Array<Object>} answers - The clarification answers.
 * @returns {Promise<Object>} The updated run data.
 */
export const answerRun = (runId, answers) =>
  api.post(`/runs/${runId}/answer`, { answers }).then((r) => r.data);

/**
 * Fetches the content of a specific file generated during a run.
 * @param {string} runId - The run ID.
 * @param {string} path - The file path to fetch.
 * @returns {Promise<Object>} File content and metadata.
 */
export const fetchRunFile = (runId, path) =>
  api.get(`/runs/${runId}/file`, { params: { path } }).then((r) => r.data);

/**
 * Fetches all generated code files for a specific run.
 * @param {string} runId - The run ID.
 * @returns {Promise<Object>} An object containing all file contents.
 */
export const fetchAllRunFiles = (runId) =>
  api.get(`/runs/${runId}/files/all`).then((r) => r.data);

// ---- human-in-the-loop ----

/**
 * Resolves the pending human checkpoint (plan / code / escalation).
 * @param {string} runId - The run ID.
 * @param {string} decision - approve | reject | retry | accept | abort.
 * @param {string} [feedback] - Optional feedback / guidance.
 * @returns {Promise<Object>} Decision result.
 */
export const decideRun = (runId, decision, feedback = "") =>
  api.post(`/runs/${runId}/decision`, { decision, feedback }).then((r) => r.data);

/**
 * Aborts a run and discards staged (unapproved) changes.
 * @param {string} runId - The run ID.
 * @returns {Promise<Object>} Abort result.
 */
export const abortRun = (runId, rollback = false) =>
  api.post(`/runs/${runId}/abort`, null, { params: { rollback } }).then((r) => r.data);

// ---- checkpoints / rollback (FR-17) ----

/**
 * Lists a run's checkpoints and the default rollback target.
 * @param {string} runId - The run ID.
 * @returns {Promise<Object>} {checkpoints, last_passing, rolled_back_to}.
 */
export const fetchCheckpoints = (runId) =>
  api.get(`/runs/${runId}/checkpoints`).then((r) => r.data);

/**
 * Aborts (if needed) and restores a checkpoint; optionally resumes from it.
 * @param {string} runId - The run ID.
 * @param {string|null} checkpointId - Checkpoint ID (null = last passing).
 * @param {boolean} [resume] - Continue the pipeline after restoring.
 * @returns {Promise<Object>} Restore details.
 */
export const rollbackRun = (runId, checkpointId = null, resume = false) =>
  api.post(`/runs/${runId}/rollback`, { checkpoint_id: checkpointId, resume }).then((r) => r.data);

/**
 * Files of a run's project as stored in the database (no content).
 * @param {string} runId
 * @returns {Promise<{files: Array, count: number, bytes: number}>}
 */
export const fetchStoredFiles = (runId) => api.get(`/runs/${runId}/stored-files`).then((r) => r.data);
