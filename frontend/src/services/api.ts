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

async function request<T>(
  path: string,
  token?: string,
  init: RequestInit = {},
): Promise<T> {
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

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  login(username: string, password: string): Promise<TokenResponse> {
    return request<TokenResponse>("/auth/login", undefined, {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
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

  processMedia(
    token: string,
    mediaId: string,
    language: Language,
  ): Promise<ProcessResponse> {
    return request<ProcessResponse>(
      `/media/${encodeURIComponent(mediaId)}/process?language=${language}`,
      token,
      { method: "POST" },
    );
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

  processRtsp(
    token: string,
    url: string,
    language: Language,
  ): Promise<ProcessResponse> {
    return request<ProcessResponse>("/media/rtsp-process", token, {
      method: "POST",
      body: JSON.stringify({ url, language }),
    });
  },

  async downloadResult(token: string, mediaId: string): Promise<Blob> {
    const headers = new Headers({ Authorization: `Bearer ${token}` });
    let response: Response;
    try {
      response = await fetch(
        `${apiBase}/media/${encodeURIComponent(mediaId)}/result`,
        { headers },
      );
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      throw new ApiError("Nie można pobrać wyniku z serwera.", 0);
    }
    if (!response.ok) {
      let message = `Nie można pobrać wyniku (${response.status}).`;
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
        // Zachowujemy czytelny komunikat domyślny dla odpowiedzi binarnej.
      }
      throw new ApiError(message, response.status);
    }
    return response.blob();
  },

  async uploadReporterReference(
    token: string,
    reporterId: string,
    file: File,
    consentRecordId: string,
  ): Promise<ReporterRegistration> {
    const form = new FormData();
    form.append("file", file);
    form.append("consent_record_id", consentRecordId);
    return request<ReporterRegistration>(
      `/media/reporters/${encodeURIComponent(reporterId)}/reference`,
      token,
      { method: "POST", body: form },
    );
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

  async downloadGlobalCsv(token: string): Promise<Blob> {
    const headers = new Headers({ Authorization: `Bearer ${token}` });
    let response: Response;
    try {
      response = await fetch(`${apiBase}/stats/global?format=csv`, { headers });
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      throw new ApiError("Nie można pobrać raportu CSV.", 0);
    }
    if (!response.ok) throw new ApiError("Nie można pobrać raportu CSV.", response.status);
    return response.blob();
  },
};
