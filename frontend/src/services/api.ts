export type Category = "FACE" | "TXT" | "VOICE";
export type Language = "pl" | "en";

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface ConfigRule {
  id: string;
  name: string;
  category: Category;
  retention_seconds: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface MediaResponse {
  id: string;
  original_filename: string;
  content_type: string;
  file_size_bytes: number;
  duration_seconds: number | null;
  status: string;
  created_at: string;
  expires_at: string | null;
}

export interface ProcessingOptions {
  language: Language;
  categories: Category[];
  retention_seconds: number;
  reporter_id?: string;
  removed_voice_terms: string[];
}

export interface ProcessResponse {
  media: MediaResponse;
  removed_words: number;
  bytes_processed: number;
  processing_seconds: number;
}

export interface ProcessingProgress {
  percent: number;
  stage: string;
  status: string;
}

export interface ProcessingReport {
  media_file_id: string | null;
  processing_runs: number;
  removed_words: number;
  processing_seconds: number;
  bytes_processed: number;
  throughput_bytes_per_second: number;
  output_bytes: number;
  media_duration_seconds: number;
  processing_ratio: number;
  faces: number;
  plates: number;
  text: number;
  asr_words: number;
  rtsp_delay_ms: number | null;
  generated_at: string;
  operator_id: string;
  last_processed_at: string | null;
}

export interface ReporterRegistration {
  reporter_id: string;
  persistence: "process-memory";
}

export interface UserCreatedResponse {
  user_id: string;
  username: string;
  scopes: string[];
  totp_secret: string;
  totp_qr: string;
}

export class ApiError extends Error {
  public constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const apiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "/api";

async function fetchResponse(
  path: string,
  token?: string,
  init: RequestInit = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(`${apiBase}${path}`, {
      ...init,
      headers,
    });
  } catch (error) {
    if (!(error instanceof TypeError)) throw error;
    throw new ApiError(
      "Nie można połączyć się z serwerem. Sprawdź połączenie i spróbuj ponownie.",
      0,
    );
  }

  if (!response.ok) {
    if (response.status === 401 && token) window.dispatchEvent(new Event("session-expired"));
    let message = `Żądanie nie powiodło się (${response.status}).`;
    try {
      const body: unknown = await response.json();
      if (
        typeof body === "object" &&
        body !== null &&
        "detail" in body &&
        typeof body.detail === "string"
      ) {
        message = body.detail;
      }
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      // Odpowiedź może być pusta lub nie zawierać JSON.
    }
    throw new ApiError(message, response.status);
  }

  return response;
}

async function request<T>(path: string, token?: string, init?: RequestInit): Promise<T> {
  const response = await fetchResponse(path, token, init);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  login(username: string, password: string, code: string): Promise<TokenResponse> {
    return request<TokenResponse>("/auth/login", undefined, {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
        totp_code: code.trim(),
      }),
    });
  },

  register(username: string, password: string): Promise<UserCreatedResponse> {
    return request<UserCreatedResponse>("/auth/register", undefined, {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
        scopes: [],
      }),
    });
  },

  getRules(token: string): Promise<ConfigRule[]> {
    return request<ConfigRule[]>("/config/rules", token);
  },

  saveRule(
    token: string,
    rule: Pick<ConfigRule, "name" | "category" | "retention_seconds" | "enabled">,
    existingId?: string,
  ): Promise<ConfigRule> {
    return request<ConfigRule>(
      existingId ? `/config/rules/${existingId}` : "/config/rules",
      token,
      {
        method: existingId ? "PUT" : "POST",
        body: JSON.stringify(rule),
      },
    );
  },

  deleteRule(token: string, ruleId: string): Promise<void> {
    return request<void>(`/config/rules/${encodeURIComponent(ruleId)}`, token, {
      method: "DELETE",
    });
  },

  async uploadMedia(token: string, file: File): Promise<MediaResponse> {
    const form = new FormData();
    form.append("file", file);
    return request<MediaResponse>("/media/upload", token, {
      method: "POST",
      body: form,
    });
  },

  processMedia(token: string, mediaId: string, options: ProcessingOptions): Promise<ProcessResponse> {
    return request<ProcessResponse>(`/media/${encodeURIComponent(mediaId)}/process`, token, {
      method: "POST", body: JSON.stringify(options),
    });
  },

  getProcessingProgress(
    token: string,
    mediaId: string,
  ): Promise<ProcessingProgress> {
    return request<ProcessingProgress>(
      `/media/${encodeURIComponent(mediaId)}/progress`,
      token,
    );
  },

  processRtsp(token: string, url: string, duration: number, jobId: string, options: ProcessingOptions): Promise<ProcessResponse> {
    return request<ProcessResponse>("/media/rtsp-process", token, {
      method: "POST", body: JSON.stringify({ ...options, url, duration_seconds: duration, job_id: jobId }),
    });
  },

  async rtspPreview(token: string, jobId: string): Promise<Blob | null> {
    const response = await fetchResponse(`/media/rtsp-preview/${jobId}`, token);
    return response.status === 204 ? null : response.blob();
  },

  async downloadResult(token: string, mediaId: string): Promise<Blob> {
    const response = await fetchResponse(`/media/${encodeURIComponent(mediaId)}/result`, token);
    return response.blob();
  },

  getResults(token: string): Promise<MediaResponse[]> {
    return request<MediaResponse[]>("/media/results", token);
  },

  async downloadOriginal(token: string, mediaId: string): Promise<{ blob: Blob; filename: string }> {
    const response = await fetchResponse(`/media/${encodeURIComponent(mediaId)}/original`, token);
    const encoded = response.headers.get("Content-Disposition")?.split("filename*=UTF-8''")[1];
    return { blob: await response.blob(), filename: encoded ? decodeURIComponent(encoded) : "oryginal" };
  },

  async uploadReporterReference(
    token: string,
    reporterId: string,
    file: File,
    consentRecordId: string,
    type: "reference" | "voice-reference" = "reference",
  ): Promise<ReporterRegistration> {
    const form = new FormData();
    form.append("file", file);
    form.append("consent_record_id", consentRecordId);
    return request<ReporterRegistration>(
      `/media/reporters/${encodeURIComponent(reporterId)}/${type}`,
      token,
      { method: "POST", body: form },
    );
  },

  removeReporter(token: string, reporterId: string): Promise<void> {
    return request(`/media/reporters/${encodeURIComponent(reporterId)}`, token, { method: "DELETE" });
  },

  getGlobalStats(token: string): Promise<ProcessingReport> {
    return request<ProcessingReport>("/stats/global", token);
  },

  getMediaStats(token: string, mediaId: string): Promise<ProcessingReport> {
    return request<ProcessingReport>(
      `/stats/media/${encodeURIComponent(mediaId)}`,
      token,
    );
  },

  async downloadCsv(token: string, mediaId?: string): Promise<Blob> {
    const path = mediaId ? `/stats/media/${encodeURIComponent(mediaId)}` : "/stats/global";
    return (await fetchResponse(`${path}?format=csv`, token)).blob();
  },
};

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
