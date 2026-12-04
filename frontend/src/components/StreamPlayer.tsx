import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "../services/api";
import type { Language, MediaResponse } from "../services/api";

interface StreamPlayerProps {
  token: string;
  onResultReady: (media: MediaResponse) => void;
}

type InputMode = "file" | "rtsp";

export default function StreamPlayer({
  token,
  onResultReady,
}: StreamPlayerProps) {
  const [mode, setMode] = useState<InputMode>("file");
  const [language, setLanguage] = useState<Language>("pl");
  const [file, setFile] = useState<File | null>(null);
  const [rtspUrl, setRtspUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [statusMessage, setStatusMessage] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const [result, setResult] = useState<MediaResponse | null>(null);
  const [isAudio, setIsAudio] = useState(false);
  const [processingProgress, setProcessingProgress] = useState(0);
  const [processingStage, setProcessingStage] = useState("");

  useEffect(
    () => () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    },
    [previewUrl],
  );

  async function showResult(media: MediaResponse) {
    const blob = await api.downloadResult(token, media.id);
    const nextUrl = URL.createObjectURL(blob);
    setPreviewUrl((current) => {
      if (current) URL.revokeObjectURL(current);
      return nextUrl;
    });
    setIsAudio(media.content_type.startsWith("audio/") || media.content_type === "audio/mpeg");
    setResult(media);
    onResultReady(media);
  }

  async function handleFileSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setStatusMessage("");
    setProcessingProgress(0);
    setProcessingStage("");
    if (!file) {
      setError("Wybierz plik MP4, MOV lub MP3.");
      return;
    }
    setBusy(true);
    let progressTimer: number | undefined;
    try {
      setStatusMessage("Wysyłanie i weryfikowanie pliku…");
      const uploaded = await api.uploadMedia(token, file);
      setStatusMessage("Plik przyjęto. Trwa pseudonimizacja…");
      setProcessingProgress(5);
      setProcessingStage("Weryfikowanie i przygotowanie pliku");
      progressTimer = window.setInterval(async () => {
        try {
          const progress = await api.getProcessingProgress(token, uploaded.id);
          setProcessingProgress(progress.percent);
          setProcessingStage(progress.stage);
        } catch {
          // Zachowujemy ostatni znany postęp przy chwilowym błędzie odpytywania.
        }
      }, 500);
      const processed = await api.processMedia(token, uploaded.id, language);
      setProcessingProgress(100);
      setProcessingStage("Zakończono");
      await showResult(processed.media);
      setStatusMessage(
        `Gotowe. Zmodyfikowano słowa: ${processed.removed_words.toLocaleString("pl-PL")}.`,
      );
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się przetworzyć pliku.",
      );
      setStatusMessage("");
    } finally {
      if (progressTimer !== undefined) window.clearInterval(progressTimer);
      setBusy(false);
    }
  }

  async function handleRtspSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setStatusMessage("");
    setProcessingProgress(0);
    setProcessingStage("");
    setBusy(true);
    try {
      setStatusMessage("Łączenie ze źródłem RTSP i przetwarzanie…");
      const processed = await api.processRtsp(token, rtspUrl.trim(), language);
      await showResult(processed.media);
      setStatusMessage("Strumień został przetworzony. Podgląd wyniku jest gotowy.");
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się przetworzyć strumienia.",
      );
      setStatusMessage("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel panel--wide" id="material" aria-labelledby="media-title">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">MATERIAŁ WEJŚCIOWY</p>
          <h2 id="media-title">Przetwarzanie materiału</h2>
        </div>
        <span className="icon-tile icon-tile--mint" aria-hidden="true">▶</span>
      </div>
      <p className="panel-description">
        Dodaj plik do 30 minut lub podaj dozwolony adres RTSP. Wideo w
        przeglądarce pokazuje wynik po przetworzeniu, nie surowy strumień RTSP.
      </p>

      <div className="segmented-control" role="group" aria-label="Źródło materiału">
        <button
          type="button"
          aria-pressed={mode === "file"}
          className={mode === "file" ? "is-selected" : ""}
          onClick={() => setMode("file")}
        >
          Plik z urządzenia
        </button>
        <button
          type="button"
          aria-pressed={mode === "rtsp"}
          className={mode === "rtsp" ? "is-selected" : ""}
          onClick={() => setMode("rtsp")}
        >
          Źródło RTSP
        </button>
      </div>

      <div className="media-workspace">
        <div className="media-form-column">
          {mode === "file" ? (
            <form className="stack-form" onSubmit={handleFileSubmit}>
              <div className="field">
                <label htmlFor="media-file">Plik wideo lub audio</label>
                <input
                  id="media-file"
                  type="file"
                  accept=".mp4,.mov,.mp3,video/mp4,video/quicktime,audio/mpeg"
                  required
                  onChange={(event) => setFile(event.target.files?.[0] ?? null)}
                />
                <span className="field-hint">
                  MP4, MOV lub MP3. Maksymalnie 30 minut, wideo 720p–4K.
                </span>
              </div>
              <LanguageSelect language={language} onChange={setLanguage} />
              <button className="button button--primary" disabled={busy}>
                {busy ? "Przetwarzanie…" : "Wgraj i pseudonimizuj"}
              </button>
            </form>
          ) : (
            <form className="stack-form" onSubmit={handleRtspSubmit}>
              <div className="field">
                <label htmlFor="rtsp-url">Adres źródła RTSP</label>
                <input
                  id="rtsp-url"
                  type="url"
                  inputMode="url"
                  placeholder="rtsp://kamera.example/live"
                  autoComplete="off"
                  required
                  value={rtspUrl}
                  onChange={(event) => setRtspUrl(event.target.value)}
                />
                <span className="field-hint">
                  Host musi być wcześniej dopuszczony na serwerze. Nie umieszczaj
                  danych logowania w adresie.
                </span>
              </div>
              <LanguageSelect language={language} onChange={setLanguage} />
              <button className="button button--primary" disabled={busy}>
                {busy ? "Łączenie i przetwarzanie…" : "Przetwórz strumień"}
              </button>
            </form>
          )}

          {error && <p className="form-message form-message--error" role="alert">{error}</p>}
          {statusMessage && <p className="form-message form-message--info" role="status">{statusMessage}</p>}
          {busy && processingStage && (
            <div className="processing-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={processingProgress}>
              <div className="processing-progress__label">
                <span>{processingStage}</span>
                <strong>{processingProgress}%</strong>
              </div>
              <div className="processing-progress__track">
                <div
                  className="processing-progress__fill"
                  style={{ width: `${processingProgress}%` }}
                />
              </div>
            </div>
          )}
        </div>

        <div className="preview-column">
          <div className="preview-heading">
            <div>
              <h3>Podgląd wyniku</h3>
              <p>{result ? result.original_filename : "Wynik pojawi się po przetworzeniu"}</p>
            </div>
            {result && <span className="status-pill">Gotowe</span>}
          </div>
          {previewUrl ? (
            <div className="preview-frame">
              {isAudio ? (
                <audio controls src={previewUrl} aria-label="Odtwarzacz przetworzonego dźwięku">
                  Twoja przeglądarka nie obsługuje odtwarzania dźwięku.
                </audio>
              ) : (
                <video
                  controls
                  preload="metadata"
                  src={previewUrl}
                  aria-label="Podgląd przetworzonego materiału wideo"
                >
                  Twoja przeglądarka nie obsługuje odtwarzania wideo.
                </video>
              )}
            </div>
          ) : (
            <div className="preview-empty" aria-live="polite">
              <span className="preview-play" aria-hidden="true">▶</span>
              <p>Brak gotowego materiału</p>
              <span>Po zakończeniu operacji podgląd pojawi się tutaj.</span>
            </div>
          )}
          {result && (
            <p className="media-id">
              Identyfikator wyniku: <code>{result.id}</code>
            </p>
          )}
        </div>
      </div>
    </section>
  );
}

interface LanguageSelectProps {
  language: Language;
  onChange: (language: Language) => void;
}

function LanguageSelect({ language, onChange }: LanguageSelectProps) {
  return (
    <div className="field">
      <label htmlFor="media-language">Język materiału</label>
      <select
        id="media-language"
        value={language}
        onChange={(event) => {
          const selected = event.target.value;
          if (selected === "pl" || selected === "en") onChange(selected);
        }}
      >
        <option value="pl">Polski</option>
        <option value="en">Angielski</option>
      </select>
    </div>
  );
}
