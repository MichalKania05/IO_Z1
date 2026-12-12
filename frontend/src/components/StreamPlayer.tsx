import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, saveBlob } from "../services/api";
import type { Category, Language, MediaResponse, ProcessingOptions } from "../services/api";

interface Props {
  token: string;
  activeReporter: string;
  onResultReady: (media: MediaResponse) => void;
}

const categories: { value: Category; label: string }[] = [
  { value: "FACE", label: "Twarze" },
  { value: "TXT", label: "Napisy i tablice" },
  { value: "VOICE", label: "Głos" },
];

function describe(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

export default function StreamPlayer({ token, activeReporter, onResultReady }: Props) {
  const [mode, setMode] = useState<"file" | "rtsp">("file");
  const [language, setLanguage] = useState<Language>("pl");
  const [enabled, setEnabled] = useState<Category[]>(["FACE", "TXT", "VOICE"]);
  const [retention, setRetention] = useState(86400);
  const [terms, setTerms] = useState("");
  const [leaveReporter, setLeaveReporter] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [rtspUrl, setRtspUrl] = useState("");
  const [rtspDuration, setRtspDuration] = useState(20);
  const [jobId, setJobId] = useState("");
  const [busy, setBusy] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const [liveUrl, setLiveUrl] = useState("");
  const [result, setResult] = useState<MediaResponse | null>(null);
  const [results, setResults] = useState<MediaResponse[]>([]);
  const [expired, setExpired] = useState(false);
  const [percent, setPercent] = useState(0);
  const [stage, setStage] = useState("");
  const selectionVersion = useRef(0);

  useEffect(() => () => { if (previewUrl) URL.revokeObjectURL(previewUrl); }, [previewUrl]);
  useEffect(() => () => { if (liveUrl) URL.revokeObjectURL(liveUrl); }, [liveUrl]);

  useEffect(() => {
    let canceled = false;
    void api.getResults(token).then((saved) => {
      if (!canceled) setResults((current) => [...current, ...saved.filter((item) => !current.some(({ id }) => id === item.id))]);
    }).catch((caught) => {
      if (!canceled) setError(describe(caught, "Nie udało się odczytać wyników."));
    });
    return () => { canceled = true; selectionVersion.current += 1; };
  }, [token]);

  useEffect(() => {
    if (!result?.expires_at) return;
    const timer = window.setTimeout(() => {
      setExpired(true);
      setPreviewUrl("");
    }, Math.max(0, new Date(result.expires_at).getTime() - Date.now()));
    return () => window.clearTimeout(timer);
  }, [result]);

  useEffect(() => {
    if (!jobId || !busy) return;
    let stopped = false;
    let running = false;
    const timer = window.setInterval(async () => {
      if (running) return;
      running = true;
      try {
        const blob = await api.rtspPreview(token, jobId);
        if (blob && !stopped) setLiveUrl(URL.createObjectURL(blob));
      } catch {
        // W razie chwilowego błędu zachowujemy ostatnią klatkę.
      } finally {
        running = false;
      }
    }, 550);
    return () => { stopped = true; window.clearInterval(timer); };
  }, [jobId, busy, token]);

  async function selectResult(media: MediaResponse) {
    const selection = ++selectionVersion.current;
    setExpired(false);
    setResult(media);
    setPreviewUrl("");
    onResultReady(media);
    const blob = await api.downloadResult(token, media.id);
    if (selection !== selectionVersion.current) return;
    if (!media.expires_at || new Date(media.expires_at).getTime() > Date.now()) {
      setPreviewUrl(URL.createObjectURL(blob));
    }
  }

  async function useSavedRules() {
    setError("");
    try {
      const rules = (await api.getRules(token)).filter((rule) => rule.enabled);
      if (!rules.length) {
        setError("Brak aktywnych zapisanych reguł.");
        return;
      }
      setEnabled(Array.from(new Set(rules.map((rule) => rule.category))));
      setRetention(Math.min(...rules.map((rule) => rule.retention_seconds)));
    } catch (caught) {
      setError(describe(caught, "Nie udało się odczytać reguł."));
    }
  }

  async function processFile(file: File, options: ProcessingOptions) {
    const uploaded = await api.uploadMedia(token, file);
    let stopped = false;
    let running = false;
    const timer = window.setInterval(async () => {
      if (running) return;
      running = true;
      try {
        const current = await api.getProcessingProgress(token, uploaded.id);
        if (!stopped) {
          setPercent(current.percent);
          setStage(current.stage);
        }
      } catch {
        // Kolejny odczyt nastąpi przy następnym odpytywaniu.
      } finally {
        running = false;
      }
    }, 650);
    try {
      return (await api.processMedia(token, uploaded.id, options)).media;
    } finally {
      stopped = true;
      window.clearInterval(timer);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessage("");
    setStage("");
    setJobId("");
    setLiveUrl("");
    if (!enabled.length) {
      setError("Wybierz co najmniej jedną kategorię.");
      return;
    }
    const options: ProcessingOptions = {
      language,
      categories: enabled,
      retention_seconds: retention,
      reporter_id: leaveReporter && activeReporter ? activeReporter : undefined,
      removed_voice_terms: enabled.includes("VOICE") ? terms.split(",").map((term) => term.trim()).filter(Boolean) : [],
    };
    setBusy(true);
    try {
      if (mode === "rtsp") {
        const id = crypto.randomUUID();
        setJobId(id);
        setMessage("Łączenie ze źródłem RTSP…");
        const { media } = await api.processRtsp(token, rtspUrl.trim(), rtspDuration, id, options);
        setResults((current) => [media, ...current]);
        await selectResult(media);
        setMessage("Zakończono przetwarzanie transmisji.");
      } else {
        const failures: string[] = [];
        let last: MediaResponse | null = null;
        for (const [index, file] of files.entries()) {
          setMessage(`Plik ${index + 1} z ${files.length} • ${file.name}`);
          setStage("Wysyłanie pliku");
          setPercent(0);
          try {
            const media = await processFile(file, options);
            last = media;
            setResults((current) => [media, ...current]);
          } catch (caught) {
            failures.push(`${file.name} • ${describe(caught, "Błąd przetwarzania.")}`);
          }
        }
        setMessage(`Przetworzono ${files.length - failures.length} z ${files.length} plików.`);
        if (last) await selectResult(last);
        if (failures.length) setError(failures.join("\n"));
      }
    } catch (caught) {
      setError(describe(caught, "Nie udało się otworzyć wyniku."));
    } finally {
      setBusy(false);
      setLiveUrl("");
    }
  }

  async function restore() {
    if (!result) return;
    setRestoring(true);
    setError("");
    try {
      const { blob, filename } = await api.downloadOriginal(token, result.id);
      saveBlob(blob, filename);
    } catch (caught) {
      setError(describe(caught, "Nie udało się pobrać oryginału."));
    } finally {
      setRestoring(false);
    }
  }

  return (
    <section className="panel panel--wide" id="material" aria-labelledby="media-title">
      <div className="panel-heading">
        <h2 id="media-title">Przetwarzanie materiału</h2>
        <span className="icon-tile icon-tile--mint" aria-hidden="true">▶</span>
      </div>
      <div className="segmented-control" role="group" aria-label="Źródło materiału">
        <button type="button" disabled={busy} aria-pressed={mode === "file"}
          className={mode === "file" ? "is-selected" : ""} onClick={() => setMode("file")}>Pliki</button>
        <button type="button" disabled={busy} aria-pressed={mode === "rtsp"}
          className={mode === "rtsp" ? "is-selected" : ""} onClick={() => setMode("rtsp")}>Strumień RTSP</button>
      </div>
      <div className="media-workspace">
        <div className="media-form-column">
          <form className="stack-form" onSubmit={submit}>
            {mode === "file" ? (
              <div className="field">
                <label htmlFor="media-files">Pliki wideo lub audio</label>
                <input id="media-files" type="file" multiple required disabled={busy}
                  accept=".mp4,.mov,.mp3" aria-describedby="media-help"
                  onChange={(event) => setFiles(Array.from(event.target.files ?? []))} />
                <span id="media-help" className="field-hint">MP4, MOV lub MP3. Do 30 min na plik, wideo 720p–4K.</span>
              </div>
            ) : (
              <>
                <div className="field">
                  <label htmlFor="rtsp-url">Adres źródła RTSP</label>
                  <input id="rtsp-url" type="url" required disabled={busy}
                    placeholder="rtsp://kamera.lan/live" value={rtspUrl}
                    onChange={(event) => setRtspUrl(event.target.value)} />
                  <span className="field-hint">Wybierz host dopuszczony w konfiguracji serwera.</span>
                </div>
                <div className="field">
                  <label htmlFor="rtsp-duration">Czas przechwytywania w sekundach</label>
                  <input id="rtsp-duration" type="number" min={1} max={1800} required disabled={busy}
                    value={Number.isNaN(rtspDuration) ? "" : rtspDuration}
                    onChange={(event) => setRtspDuration(event.target.valueAsNumber)} />
                </div>
              </>
            )}
            <fieldset className="mask-options" disabled={busy}>
              <legend>Dane do zamaskowania</legend>
              {categories.map(({ value, label }) => (
                <label className="mask-option" key={value}>
                  <input type="checkbox" checked={enabled.includes(value)} onChange={(event) => {
                    const checked = event.target.checked;
                    setEnabled((current) => checked ? [...current, value] : current.filter((item) => item !== value));
                  }} />
                  {label}
                </label>
              ))}
              <button className="button button--quiet" type="button" onClick={() => void useSavedRules()}>Wczytaj reguły</button>
            </fieldset>
            {activeReporter && (
              <label className="mask-option">
                <input type="checkbox" checked={leaveReporter} disabled={busy}
                  onChange={(event) => setLeaveReporter(event.target.checked)} />
                Zastosuj wyjątek dla reportera {activeReporter}
              </label>
            )}
            {enabled.includes("VOICE") && (
              <div className="field">
                <label htmlFor="voice-terms">Frazy do wyciszenia (opcjonalne)</label>
                <input id="voice-terms" value={terms} disabled={busy} maxLength={3660}
                  aria-describedby="voice-terms-help" onChange={(event) => setTerms(event.target.value)} />
                <span id="voice-terms-help" className="field-hint">Oddziel przecinkami.</span>
              </div>
            )}
            <div className="media-option-row">
              <div className="field">
                <label htmlFor="media-language">Język materiału</label>
                <select id="media-language" value={language} disabled={busy}
                  onChange={(event) => setLanguage(event.target.value as Language)}>
                  <option value="pl">Polski</option><option value="en">Angielski</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="media-retention">Retencja w sekundach</label>
                <input id="media-retention" type="number" min={5} max={604800} required disabled={busy}
                  aria-describedby="retention-help" value={Number.isNaN(retention) ? "" : retention}
                  onChange={(event) => setRetention(event.target.valueAsNumber)} />
                <span id="retention-help" className="field-hint">Od 5 sekund do 7 dni.</span>
              </div>
            </div>
            <button className="button button--primary" disabled={busy}>
              {busy ? "Przetwarzanie…" : "Uruchom pseudonimizację"}
            </button>
          </form>
          {message && <p className="form-message form-message--info" role="status">{message}</p>}
          {error && <p className="form-message form-message--error media-errors" role="alert">{error}</p>}
          {busy && mode === "file" && stage && (
            <div className="processing-progress">
              <label htmlFor="media-progress">{stage}</label>
              <progress id="media-progress" value={percent} max={100} />
            </div>
          )}
        </div>

        <div className="preview-column">
          <div className="preview-heading">
            <div>
              <h3>{busy && mode === "rtsp" ? "Podgląd na żywo" : "Podgląd wyniku"}</h3>
              {result && !(busy && mode === "rtsp") && <p>{result.original_filename}</p>}
            </div>
          </div>
          {busy && mode === "rtsp" ? (
            <>
              {liveUrl ? (
                <div className="preview-frame"><img src={liveUrl} alt="Zamaskowana klatka RTSP" /></div>
              ) : <div className="preview-empty">Oczekiwanie na pierwszą klatkę</div>}
              {jobId && <p className="media-id">Identyfikator transmisji <code>{jobId}</code></p>}
            </>
          ) : previewUrl ? (
            <div className="preview-frame">
              {result?.content_type.startsWith("audio/") ? (
                <audio controls src={previewUrl} aria-label="Przetworzona ścieżka audio" />
              ) : <video controls preload="metadata" src={previewUrl} aria-label="Przetworzone wideo" />}
            </div>
          ) : <div className="preview-empty">{expired ? "Wynik wygasł" : "Brak gotowego materiału"}</div>}
          {result && !expired && !(busy && mode === "rtsp") && (
            <div className="heading-actions media-result-actions">
              {previewUrl && <a className="button button--outline" href={previewUrl} download={result.original_filename}>Pobierz wynik</a>}
              <button className="button button--quiet" type="button" disabled={restoring}
                onClick={() => void restore()}>{restoring ? "Odszyfrowywanie…" : "Pobierz oryginał"}</button>
            </div>
          )}
          {results.length > 0 && (
            <div className="field">
              <label htmlFor="previous-result">Gotowe wyniki</label>
              <select id="previous-result" value={result?.id ?? ""} disabled={busy}
                onChange={(event) => {
                  const media = results.find((item) => item.id === event.target.value);
                  if (media) void selectResult(media).catch((caught) => setError(describe(caught, "Błąd odczytu wyniku.")));
                }}>
                <option value="" disabled>Wybierz wynik</option>
                {results.map((item) => <option key={item.id} value={item.id}>{item.original_filename}</option>)}
              </select>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
