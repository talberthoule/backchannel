import type { MeetingMatch, MeetingSearchMode, AgentConfig, AppMeta, AsrFitReport, CallSegment, CustomEndpoint, DiarizationBenchmarkResult, DiarizationDiagnostics, Directive, Document, EndpointProbeResult, EnhanceInsightsResult, KnowledgeRecord, KnowledgeSource, LocalFitReport, LocalFitSummary, MeetingType, ModelDownload, ModelDownloadsStatus, ModelInfo, ModelPricingResponse, Offering, PiiEgressEntry, PiiPreview, PiiSessionSummary, PiiShieldSettings, PiiShieldStatus, PrivacyConfig, Question, ReleaseNote, Session, SessionAgent, SessionGroup, SessionSynthesis, Speaker, TokenUsageSummary, TranscriptionConfig, TranscriptionJob, TranscriptEntry } from "../types";

const BASE = "/api";

async function errorDetail(response: Response): Promise<string> {
  // Proxies may return HTML containing upstream diagnostic details.
  try {
    const data = await response.json();
    if (typeof data?.detail === "string" && data.detail.trim()) return data.detail.slice(0, 1000);
  } catch { /* Show the status without echoing an arbitrary response body. */ }
  return `Request failed (HTTP ${response.status})`;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) {
    const detail = await errorDetail(res);
    throw new Error(`API error ${res.status}: ${detail}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

// Sessions
export const createSession = (name: string, data?: { meeting_type?: MeetingType; meeting_context?: string }) =>
  request<Session>("/sessions", { method: "POST", body: JSON.stringify({ name, ...data }) });

export const searchMeetings = (query: string, mode: MeetingSearchMode, offset: number, signal: AbortSignal) =>
  request<{ matches: MeetingMatch[]; has_more: boolean }>("/sessions/search", {
    method: "POST",
    body: JSON.stringify({ query, mode, offset }),
    cache: "no-store",
    signal,
  });

export const listSessions = (signal?: AbortSignal) => request<Session[]>("/sessions", { signal });

export const getSession = (id: string, signal?: AbortSignal) => request<Session>(`/sessions/${encodeURIComponent(id)}`, { signal });

export const updateSession = (id: string, data: Partial<Session>) =>
  request<Session>(`/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });

export const deleteSession = (id: string) =>
  request<void>(`/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });

export const enhanceInsights = (id: string) =>
  request<EnhanceInsightsResult>(`/sessions/${encodeURIComponent(id)}/enhance-insights`, { method: "POST" });

export const getEnhancementStatus = (id: string, runId: string, signal?: AbortSignal) =>
  request<EnhanceInsightsResult>(`/sessions/${encodeURIComponent(id)}/enhance-insights/${encodeURIComponent(runId)}`, { signal });

export const getLatestEnhancement = (id: string, signal?: AbortSignal) =>
  request<EnhanceInsightsResult | null>(`/sessions/${encodeURIComponent(id)}/enhance-insights/latest`, { signal });

export function pollDelay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted();
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, ms);
    function abort() {
      clearTimeout(timer);
      reject(signal?.reason);
    }
    signal?.addEventListener("abort", abort, { once: true });
  });
}

export async function waitForEnhancement(
  id: string,
  initial: EnhanceInsightsResult,
  onProgress: (result: EnhanceInsightsResult) => void,
  signal?: AbortSignal,
): Promise<EnhanceInsightsResult> {
  signal?.throwIfAborted();
  let result = initial;
  while (result.status === "running" && result.run_id) {
    onProgress(result);
    await pollDelay(1000, signal);
    result = await getEnhancementStatus(id, result.run_id, signal);
    signal?.throwIfAborted();
  }
  return result;
}

export const getSynthesis = (id: string, mode = "post_call", includeHistory = false, signal?: AbortSignal) =>
  request<SessionSynthesis | null>(
    `/sessions/${encodeURIComponent(id)}/synthesis?mode=${encodeURIComponent(mode)}&include_history=${includeHistory}`,
    { signal },
  );

export const refreshSynthesis = (id: string, mode = "post_call") =>
  request<SessionSynthesis>(`/sessions/${encodeURIComponent(id)}/synthesis/refresh?mode=${encodeURIComponent(mode)}`, { method: "POST" });

export const analyzeSession = (id: string) =>
  request<{ analyzed: number; session_id: string }>(`/sessions/${encodeURIComponent(id)}/analyze`, { method: "POST" });

export const getTokenUsage = (id: string, signal?: AbortSignal) =>
  request<TokenUsageSummary>(`/sessions/${encodeURIComponent(id)}/token-usage`, { signal });

// Directives
export const createDirective = (sessionId: string, text: string) =>
  request<Directive>(`/sessions/${encodeURIComponent(sessionId)}/directives`, {
    method: "POST",
    body: JSON.stringify({ text }),
  });

export const listDirectives = (sessionId: string, signal?: AbortSignal) =>
  request<Directive[]>(`/sessions/${encodeURIComponent(sessionId)}/directives`, { signal });

export const updateDirective = (sessionId: string, id: string, data: Partial<Directive>) =>
  request<Directive>(`/sessions/${encodeURIComponent(sessionId)}/directives/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(data),
  });

export const deleteDirective = (sessionId: string, id: string) =>
  request<void>(`/sessions/${encodeURIComponent(sessionId)}/directives/${encodeURIComponent(id)}`, { method: "DELETE" });

// Documents
export const uploadDocument = async (sessionId: string, file: File, prepareForAsk = false): Promise<Document> => {
  const form = new FormData();
  form.append("file", file);
  const query = prepareForAsk ? "?prepare_for_ask=true" : "";
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/documents${query}`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    let detail = "";
    try {
      detail = (await res.json()).detail ?? "";
    } catch {
      // non-JSON error body
    }
    throw new Error(detail || `Upload failed: ${res.status}`);
  }
  return res.json();
};

export const listDocuments = (sessionId: string, signal?: AbortSignal) =>
  request<Document[]>(`/sessions/${encodeURIComponent(sessionId)}/documents`, { signal });

export const deleteDocument = (sessionId: string, id: string) =>
  request<void>(`/sessions/${encodeURIComponent(sessionId)}/documents/${encodeURIComponent(id)}`, { method: "DELETE" });

// Questions
export const listQuestions = (sessionId: string, signal?: AbortSignal) =>
  request<Question[]>(`/sessions/${encodeURIComponent(sessionId)}/questions`, { signal });

export const updateQuestion = (sessionId: string, id: string, data: Partial<Question>) =>
  request<Question>(`/sessions/${encodeURIComponent(sessionId)}/questions/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(data),
  });

// Speakers
export const createSpeaker = (
  sessionId: string,
  data: { name: string; role?: string; color?: string; is_user?: boolean; speaker_type?: "team" | "external" },
) =>
  request<Speaker>(`/sessions/${encodeURIComponent(sessionId)}/speakers`, { method: "POST", body: JSON.stringify(data) });

export const listSpeakers = (sessionId: string, signal?: AbortSignal) =>
  request<Speaker[]>(`/sessions/${encodeURIComponent(sessionId)}/speakers`, { signal });

export const updateSpeaker = (sessionId: string, id: string, data: Partial<Speaker>) =>
  request<Speaker>(`/sessions/${encodeURIComponent(sessionId)}/speakers/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });

export const mergeSpeaker = (sessionId: string, sourceId: string, targetId: string) =>
  request<{ source_speaker_id: string; target_speaker_id: string; transcript_entries_updated: number; questions_updated: number }>(
    `/sessions/${encodeURIComponent(sessionId)}/speakers/${encodeURIComponent(sourceId)}/merge`,
    { method: "POST", body: JSON.stringify({ target_speaker_id: targetId }) },
  );

export const deleteSpeaker = (sessionId: string, id: string) =>
  request<void>(`/sessions/${encodeURIComponent(sessionId)}/speakers/${encodeURIComponent(id)}`, { method: "DELETE" });

export const updateTranscriptSpeaker = (sessionId: string, transcriptId: string, speakerId: string | null) =>
  request<TranscriptEntry>(`/sessions/${encodeURIComponent(sessionId)}/transcripts/${encodeURIComponent(transcriptId)}`, { method: "PATCH", body: JSON.stringify({ speaker_id: speakerId }) });

export const listTranscripts = (sessionId: string, signal?: AbortSignal) =>
  request<TranscriptEntry[]>(`/sessions/${encodeURIComponent(sessionId)}/transcripts`, { signal });

// Call Segments
export const listSegments = (sessionId: string, signal?: AbortSignal) =>
  request<CallSegment[]>(`/sessions/${encodeURIComponent(sessionId)}/segments`, { signal });

// Import transcript/audio
export const importTranscript = async (sessionId: string, file: File): Promise<{ imported: number; filename: string }> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/import/transcript`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error(`Import failed: ${res.status}`);
  return res.json();
};

export const importAudio = async (sessionId: string, file: File): Promise<TranscriptionJob> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/import/audio`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error(`Import failed: ${res.status}`);
  return res.json();
};

// Models
export const listModels = (signal?: AbortSignal) => request<ModelInfo[]>("/models", { signal });

export const getModelPricing = (signal?: AbortSignal) => request<ModelPricingResponse>("/models/pricing", { signal });

// App metadata (version + release notes)
export const getAppMeta = (signal?: AbortSignal) => request<AppMeta>("/meta", { signal });

export const listReleaseNotes = (signal?: AbortSignal) => request<ReleaseNote[]>("/meta/release-notes", { signal });

export const segmentAudioUrl = (sessionId: string, segmentNumber: number) =>
  `${BASE}/sessions/${encodeURIComponent(sessionId)}/segments/${encodeURIComponent(segmentNumber)}/audio`;

export const retranscribeSession = (sessionId: string, modelId: string) =>
  request<TranscriptionJob>(`/sessions/${encodeURIComponent(sessionId)}/retranscribe`, {
    method: "POST",
    body: JSON.stringify({ model_id: modelId }),
  });

const transcriptionJobPath = (sessionId: string, kind: TranscriptionJob["kind"]) =>
  kind === "audio_import"
    ? `/sessions/${encodeURIComponent(sessionId)}/import/audio`
    : `/sessions/${encodeURIComponent(sessionId)}/retranscribe`;

export const transcriptionJobActive = (job: TranscriptionJob) =>
  job.status === "queued" || job.status === "running" || job.status === "canceling";

export const getTranscriptionJob = (sessionId: string, kind: TranscriptionJob["kind"], signal?: AbortSignal) =>
  request<TranscriptionJob>(
    `${transcriptionJobPath(sessionId, kind)}${kind === "audio_import" ? "/status" : ""}`,
    { signal },
  );

export const cancelTranscriptionJob = (sessionId: string, kind: TranscriptionJob["kind"]) =>
  request<TranscriptionJob>(transcriptionJobPath(sessionId, kind), { method: "DELETE" });

export async function waitForTranscriptionJob(
  sessionId: string,
  initial: TranscriptionJob,
  onProgress: (job: TranscriptionJob) => void,
  pollMs = 1000,
  signal?: AbortSignal,
): Promise<TranscriptionJob> {
  signal?.throwIfAborted();
  let job = initial;
  while (transcriptionJobActive(job)) {
    onProgress(job);
    await pollDelay(pollMs, signal);
    job = await getTranscriptionJob(sessionId, job.kind, signal);
    signal?.throwIfAborted();
  }
  onProgress(job);
  return job;
}

export const chat = (modelId: string, sessionIds: string[], messages: { role: string; content: string }[]) =>
  request<{ reply: string }>("/chat", {
    method: "POST",
    body: JSON.stringify({ model_id: modelId, session_ids: sessionIds, messages }),
  });

// A self-hosted endpoint can hang for LLM_SELF_HOSTED_TIMEOUT_SECONDS (900s)
// and the cloud path has no explicit timeout either; the live ask bar's
// target is 4 seconds, so a client-side abort keeps a stuck request from
// blocking every later ask for minutes (ALP-178). request() already forwards
// any RequestInit field, including signal, so no change there is needed.
const ASK_TIMEOUT_MS = 60_000;

export const askSession = (sessionId: string, modelId: string, question: string) =>
  request<Question>(`/sessions/${encodeURIComponent(sessionId)}/ask`, {
    method: "POST",
    body: JSON.stringify({ model_id: modelId, question }),
    signal: AbortSignal.timeout(ASK_TIMEOUT_MS),
  });

// Credentials (workspace API keys)
export interface CredentialInfo {
  provider: string;
  configured: boolean;
  env_fallback: boolean;
  masked: string;
  connected: boolean;
}

export const listCredentials = (signal?: AbortSignal) => request<CredentialInfo[]>("/credentials", { signal });

export const saveCredential = (provider: string, apiKey: string) =>
  request<CredentialInfo & { message?: string }>(`/credentials/${encodeURIComponent(provider)}`, {
    method: "PUT",
    body: JSON.stringify({ api_key: apiKey }),
  });

export const deleteCredential = (provider: string) =>
  request<void>(`/credentials/${encodeURIComponent(provider)}`, { method: "DELETE" });

export const testCredential = (provider: string) =>
  request<{ ok: boolean; message: string }>(`/credentials/${encodeURIComponent(provider)}/test`, { method: "POST" });

// Self-hosted OpenAI-compatible endpoints (LM Studio, Ollama, vLLM, LiteLLM).
// Each endpoint's models become named entries in the model list, so they are
// managed here rather than as a single provider credential.
export const OPENAI_COMPATIBLE_PROVIDER = "openai-compatible";

export interface EndpointPayload {
  name?: string;
  base_url?: string;
  /** Omit to keep the stored key; empty string clears it. */
  api_key?: string;
  models?: { id: string; label?: string }[];
  enabled?: boolean;
  confirm_off_prem?: boolean;
}

export const listEndpoints = () => request<CustomEndpoint[]>("/endpoints");

export const createEndpoint = (data: EndpointPayload) =>
  request<CustomEndpoint>("/endpoints", { method: "POST", body: JSON.stringify(data) });

export const updateEndpoint = (id: string, data: EndpointPayload) =>
  request<CustomEndpoint>(`/endpoints/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(data) });

export const deleteEndpoint = (id: string) =>
  request<void>(`/endpoints/${encodeURIComponent(id)}`, { method: "DELETE" });

export const testEndpoint = (id: string) =>
  request<EndpointProbeResult & { endpoint: CustomEndpoint }>(`/endpoints/${encodeURIComponent(id)}/test`, {
    method: "POST",
  });

/** Check a base URL before saving it, and list the models it serves. */
export const probeEndpoint = (baseUrl: string, apiKey = "") =>
  request<EndpointProbeResult>("/endpoints/probe", {
    method: "POST",
    body: JSON.stringify({ base_url: baseUrl, api_key: apiKey }),
  });

// Diagnostics
export const getDiarizationDiagnostics = () =>
  request<DiarizationDiagnostics>("/diagnostics/diarization");

export const updateDiarizationConfig = (data: { selected_live_diarizer?: "lightweight" | "sortformer"; speaker_similarity_threshold?: number }) =>
  request<DiarizationDiagnostics>("/diagnostics/diarization/config", {
    method: "PATCH",
    body: JSON.stringify(data),
  });

export interface VoiceProfileStatus {
  enrolled: boolean;
}

export const getVoiceProfileStatus = () =>
  request<VoiceProfileStatus>("/diagnostics/diarization/voice-profile");

export const replaceVoiceProfile = async (file: File): Promise<VoiceProfileStatus> => {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${BASE}/diagnostics/diarization/voice-profile`, {
    method: "PUT",
    body: form,
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response));
  }
  return response.json();
};

export const deleteVoiceProfile = () =>
  request<void>("/diagnostics/diarization/voice-profile", { method: "DELETE" });

// Local Model Fit Test
export const getLocalFitSummary = () =>
  request<LocalFitSummary>("/diagnostics/local-fit");

export const runLocalFit = () =>
  request<LocalFitReport>("/diagnostics/local-fit/run", { method: "POST" });

export const applyLocalFitIntervals = (
  modelId: string,
  updates: { slug: string; interval_seconds: number }[],
) =>
  request<{ applied: Record<string, number> }>("/diagnostics/local-fit/apply", {
    method: "POST",
    body: JSON.stringify({ model_id: modelId, updates }),
  });

export const runAsrFit = async (file: File): Promise<AsrFitReport> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/diagnostics/local-fit/asr`, { method: "POST", body: form });
  if (!res.ok) {
    const detail = await errorDetail(res);
    throw new Error(detail);
  }
  return res.json();
};

export const getPrivacyConfig = (signal?: AbortSignal) => request<PrivacyConfig>("/privacy", { signal });

export const updatePrivacyConfig = (localOnly: boolean) =>
  request<PrivacyConfig>("/privacy", {
    method: "PUT",
    body: JSON.stringify({ local_only: localOnly }),
  });

export const getPiiShield = (signal?: AbortSignal) => request<PiiShieldStatus>("/pii-shield", { signal });

export const updatePiiShield = (update: Partial<PiiShieldSettings>) =>
  request<PiiShieldStatus>("/pii-shield", { method: "PUT", body: JSON.stringify(update) });

export const previewPiiShield = (text: string, sessionId?: string) =>
  request<PiiPreview>("/pii-shield/preview", {
    method: "POST",
    body: JSON.stringify({ text, session_id: sessionId ?? null }),
  });

export const getPiiEgress = (limit = 50) =>
  request<{ enabled: boolean; entries: PiiEgressEntry[] }>(`/pii-shield/egress?limit=${limit}`);

export const clearPiiEgress = () => request<void>("/pii-shield/egress", { method: "DELETE" });

export const installPiiNer = () =>
  request<ModelDownload>("/pii-shield/ner/install", { method: "POST" });

// Model downloads
export const getModelDownloads = () => request<ModelDownloadsStatus>("/model-downloads");

export const retryModelDownload = (key: string) =>
  request<ModelDownload>(`/model-downloads/${encodeURIComponent(key)}/retry`, { method: "POST" });

export const dismissModelDownload = (key: string) =>
  request<void>(`/model-downloads/${encodeURIComponent(key)}`, { method: "DELETE" });

export const getSessionPiiSummary = (sessionId: string, signal?: AbortSignal) =>
  request<PiiSessionSummary>(`/sessions/${encodeURIComponent(sessionId)}/pii/summary`, { signal });

export const protectSessionPii = (sessionId: string) =>
  request<{ changed: Record<string, number>; vault_entries: number }>(`/sessions/${encodeURIComponent(sessionId)}/pii/protect`, {
    method: "POST",
  });

export const getTranscriptionConfig = () =>
  request<TranscriptionConfig>("/diagnostics/transcription");

export interface TranscriptionReadiness {
  ready: boolean;
  model_id: string;
  provider: string;
  reason: string;
}

export const getTranscriptionReadiness = (signal?: AbortSignal) =>
  request<TranscriptionReadiness>("/diagnostics/transcription/readiness", { signal });

export const updateTranscriptionConfig = (data: {
  batch_model_id?: string;
  live_preview_model_id?: string;
  language?: string;
}) =>
  request<TranscriptionConfig>("/diagnostics/transcription/config", {
    method: "PATCH",
    body: JSON.stringify(data),
  });

export const runSortformerBenchmark = async (file: File): Promise<DiarizationBenchmarkResult> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/diagnostics/diarization/sortformer/benchmark`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    const text = await errorDetail(res);
    throw new Error(`Benchmark failed ${res.status}: ${text}`);
  }
  return res.json();
};

// Offerings
export const listOfferings = (vendor?: string, category?: string) => {
  const params = new URLSearchParams();
  if (vendor) params.set("vendor", vendor);
  if (category) params.set("category", category);
  params.set("active_only", "false");
  const qs = params.toString();
  return request<Offering[]>(`/offerings${qs ? `?${qs}` : ""}`);
};

export const createOffering = (data: Omit<Offering, "id" | "created_at" | "updated_at">) =>
  request<Offering>("/offerings", { method: "POST", body: JSON.stringify(data) });

export const updateOffering = (id: string, data: Partial<Offering>) =>
  request<Offering>(`/offerings/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });

export const deleteOffering = (id: string) =>
  request<void>(`/offerings/${encodeURIComponent(id)}`, { method: "DELETE" });

export const importOfferings = async (file: File): Promise<{ created: number; skipped: number; total_rows: number }> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/offerings/import`, { method: "POST", body: form });
  if (!res.ok) throw new Error(`Import failed: ${res.status}`);
  return res.json();
};

export const seedOfferings = (replace = false) =>
  request<{ created?: number; replaced?: boolean; message?: string }>(`/offerings/seed${replace ? "?replace=true" : ""}`, { method: "POST" });

export const listOfferingVendors = () => request<string[]>("/offerings/vendors");
export const listOfferingCategories = () => request<string[]>("/offerings/categories");
export const listOfferingTags = () => request<string[]>("/offerings/tags");

// Knowledge Sources
export const listKnowledgeSources = (signal?: AbortSignal) => request<KnowledgeSource[]>("/knowledge", { signal });

export const createKnowledgeSource = (data: { name: string; source_type: string; description?: string }) =>
  request<KnowledgeSource>("/knowledge", { method: "POST", body: JSON.stringify(data) });

export const updateKnowledgeSource = (id: string, data: Partial<KnowledgeSource>) =>
  request<KnowledgeSource>(`/knowledge/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });

export const deleteKnowledgeSource = (id: string) =>
  request<{ ok: boolean }>(`/knowledge/${encodeURIComponent(id)}`, { method: "DELETE" });

export const listKnowledgeRecords = (sourceId: string, signal?: AbortSignal) =>
  request<KnowledgeRecord[]>(`/knowledge/${encodeURIComponent(sourceId)}/records`, { signal });

export const createKnowledgeRecord = (sourceId: string, data: { title: string; body: string }) =>
  request<KnowledgeRecord>(`/knowledge/${encodeURIComponent(sourceId)}/records`, { method: "POST", body: JSON.stringify(data) });

export const updateKnowledgeRecord = (recordId: string, data: Partial<KnowledgeRecord>) =>
  request<KnowledgeRecord>(`/knowledge/records/${encodeURIComponent(recordId)}`, { method: "PATCH", body: JSON.stringify(data) });

export const deleteKnowledgeRecord = (recordId: string) =>
  request<{ ok: boolean }>(`/knowledge/records/${encodeURIComponent(recordId)}`, { method: "DELETE" });

export const importKnowledgeRecords = async (sourceId: string, file: File): Promise<{ created: number; skipped: number; total_rows: number }> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/knowledge/${encodeURIComponent(sourceId)}/records/import`, { method: "POST", body: form });
  if (!res.ok) throw new Error(`Import failed: ${res.status}`);
  return res.json();
};

export const uploadKnowledgeFile = async (sourceId: string, file: File): Promise<{ record_id: string; title: string; chars: number }> => {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/knowledge/${encodeURIComponent(sourceId)}/files`, { method: "POST", body: form });
  if (!res.ok) throw new Error(`Upload failed: ${res.status}`);
  return res.json();
};

// Agents
export const listAgents = (signal?: AbortSignal) => request<AgentConfig[]>("/agents", { signal });
export const updateAgent = (slug: string, data: Partial<AgentConfig>) =>
  request<AgentConfig>(`/agents/${encodeURIComponent(slug)}`, { method: "PATCH", body: JSON.stringify(data) });
export const resetAgentPrompt = (slug: string) =>
  request<AgentConfig>(`/agents/reset/${encodeURIComponent(slug)}`, { method: "POST" });

// Session Agent Overrides
export const listSessionAgents = (sessionId: string) =>
  request<SessionAgent[]>(`/sessions/${encodeURIComponent(sessionId)}/agents`);
export const setSessionAgents = (sessionId: string, overrides: { agent_slug: string; enabled: boolean }[]) =>
  request<SessionAgent[]>(`/sessions/${encodeURIComponent(sessionId)}/agents`, { method: "PUT", body: JSON.stringify(overrides) });

// Session Groups
export const listGroups = () => request<SessionGroup[]>("/groups");
export const createGroup = (name: string) =>
  request<SessionGroup>("/groups", { method: "POST", body: JSON.stringify({ name }) });
export const updateGroup = (id: string, data: Partial<SessionGroup>) =>
  request<SessionGroup>(`/groups/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });
export const deleteGroup = (id: string) =>
  request<void>(`/groups/${encodeURIComponent(id)}`, { method: "DELETE" });
