import { useCallback, useEffect, useState } from "react";
import { api, ApiError, saveBlob } from "../services/api";
import type { MediaResponse, ProcessingReport } from "../services/api";

interface StatsViewProps {
  token: string;
  selectedMedia: MediaResponse | null;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 1 }).format(value)} ${units[unitIndex]}`;
}

function formatDuration(seconds: number): string {
  if (seconds < 60) {
    return `${new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 1 }).format(seconds)} s`;
  }
  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = Math.round(seconds % 60);
  return `${minutes} min ${remainingSeconds} s`;
}

function formatDate(value: string | null): string {
  if (!value) return "Brak danych";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Brak danych";
  return new Intl.DateTimeFormat("pl-PL", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export default function StatsView({ token, selectedMedia }: StatsViewProps) {
  const [globalReport, setGlobalReport] = useState<ProcessingReport | null>(null);
  const [mediaReport, setMediaReport] = useState<ProcessingReport | null>(null);
  const [globalError, setGlobalError] = useState("");
  const [mediaError, setMediaError] = useState("");
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [scope, setScope] = useState<"global" | "media">("global");
  const isMedia = scope === "media" && selectedMedia !== null;

  const refresh = useCallback(async () => {
    setLoading(true);
    setGlobalError("");
    setMediaError("");
    try {
      const [globalResult, mediaResult] = await Promise.allSettled([
        api.getGlobalStats(token),
        selectedMedia ? api.getMediaStats(token, selectedMedia.id) : Promise.resolve(null),
      ]);
      if (globalResult.status === "fulfilled") {
        setGlobalReport(globalResult.value);
      } else {
        setGlobalReport(null);
        setGlobalError(
          globalResult.reason instanceof ApiError
            ? globalResult.reason.message
            : "Nie udało się pobrać statystyk globalnych.",
        );
      }
      if (!selectedMedia) {
        setMediaReport(null);
      } else if (mediaResult.status === "fulfilled") {
        setMediaReport(mediaResult.value);
      } else {
        setMediaReport(null);
        setMediaError(
          mediaResult.reason instanceof ApiError
            ? mediaResult.reason.message
            : "Nie udało się pobrać statystyk pliku.",
        );
      }
    } finally {
      setLoading(false);
    }
  }, [selectedMedia, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);
  useEffect(() => { if (selectedMedia) setScope("media"); }, [selectedMedia]);

  async function exportCsv() {
    setExporting(true);
    try {
      const blob = await api.downloadCsv(token, isMedia ? selectedMedia.id : undefined);
      saveBlob(blob, isMedia ? "raport-pliku.csv" : "raport-globalny.csv");
    } catch (caught) {
      const message =
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się wyeksportować raportu.";
      if (isMedia) setMediaError(message);
      else setGlobalError(message);
    } finally {
      setExporting(false);
    }
  }

  const currentReport = isMedia ? mediaReport : globalReport;
  const currentError = isMedia ? mediaError : globalError;
  const reportName = isMedia ? selectedMedia.original_filename : "Raport globalny";

  return (
    <section className="panel stats-panel" id="statystyki" aria-labelledby="stats-title">
      <div className="panel-heading">
        <div>
          <h2 id="stats-title">Statystyki</h2>
        </div>
        <div className="heading-actions">
          <button
            className="button button--quiet"
            type="button"
            onClick={() => void refresh()}
            disabled={loading}
          >
            {loading ? "Odświeżanie…" : "Odśwież"}
          </button>
          <button
            className="button button--outline"
            type="button"
            onClick={() => void exportCsv()}
            disabled={exporting}
          >
            {exporting ? "Eksportowanie…" : "Pobierz CSV"}
          </button>
        </div>
      </div>

      <div className="segmented-control" role="group" aria-label="Zakres raportu">
        <button type="button" aria-pressed={!isMedia} className={!isMedia ? "is-selected" : ""}
          onClick={() => setScope("global")}>Globalnie</button>
        <button type="button" aria-pressed={isMedia} className={isMedia ? "is-selected" : ""}
          disabled={!selectedMedia} onClick={() => setScope("media")}>Wybrany plik</button>
      </div>
      {currentError && <p className="notice notice--error" role="alert">{currentError}</p>}

      {currentReport ? (
        <>
          <div className="stats-report-title">
            <h3>{reportName}</h3>
            {currentReport.last_processed_at && (
              <span>Ostatnie przetwarzanie: {formatDate(currentReport.last_processed_at)}</span>
            )}
          </div>
          <dl className="stats-grid">
            <StatCard
              label="Wyciszone słowa"
              value={currentReport.removed_words.toLocaleString("pl-PL")}
              detail="Słowa dopasowane do wskazanych fraz"
              accent="lavender"
            />
            <StatCard
              label="Czas przetwarzania"
              value={formatDuration(currentReport.processing_seconds)}
              detail={`${formatDuration(currentReport.media_duration_seconds)} materiału • ${currentReport.processing_ratio.toFixed(2)}×`}
              accent="mint"
            />
            <StatCard
              label="Wolumen wejściowy"
              value={formatBytes(currentReport.bytes_processed)}
              detail={`${formatBytes(currentReport.output_bytes)} na wyjściu`}
              accent="peach"
            />
            <StatCard
              label="Średnia przepustowość"
              value={`${formatBytes(currentReport.throughput_bytes_per_second)}/s`}
              detail="Ilość danych na sekundę przetwarzania"
              accent="blue"
            />
          </dl>
          <div className="report-metadata">
            <span>Wygenerowano {formatDate(currentReport.generated_at)}</span>
            <span>Operator <code>{currentReport.operator_id}</code></span>
          </div>
          <table className="detection-table">
            <caption>Detekcja i rozpoznawanie</caption>
            <thead><tr><th scope="col">Kategoria</th><th scope="col">Licznik</th><th scope="col">Cel DIW</th></tr></thead>
            <tbody>
              <tr><th scope="row">Twarze</th><td>{currentReport.faces}</td><td>Recall ≥ 97%</td></tr>
              <tr><th scope="row">Tablice</th><td>{currentReport.plates}</td><td>Recall ≥ 95%</td></tr>
              <tr><th scope="row">Napisy</th><td>{currentReport.text}</td><td>Recall ≥ 95%</td></tr>
              <tr><th scope="row">Słowa w transkrypcji</th><td>{currentReport.asr_words}</td><td>WER ≤ 10%</td></tr>
            </tbody>
          </table>
          <p className="field-hint">Recall i WER mierzy się na materiale z ręcznymi oznaczeniami.</p>
          {currentReport.rtsp_delay_ms !== null &&
            <p>Maksymalny czas przekazania fragmentu RTSP <strong>{formatDuration(currentReport.rtsp_delay_ms / 1000)}</strong></p>}
        </>
      ) : (
        <div className="stats-empty">
          <span className="stats-empty-icon" aria-hidden="true">▤</span>
          <h3>{loading ? "Wczytywanie statystyk…" : "Brak zapisanych metryk"}</h3>
          <p>
            {selectedMedia
              ? currentError
                ? "Sprawdź wymagane uprawnienia lub spróbuj ponownie."
                : "Dla tego materiału nie zapisano jeszcze metryk przetwarzania."
              : "Po przetworzeniu materiałów podsumowanie pojawi się w tym miejscu."}
          </p>
        </div>
      )}
    </section>
  );
}

interface StatCardProps {
  label: string;
  value: string;
  detail: string;
  accent: "lavender" | "mint" | "peach" | "blue";
}

function StatCard({ label, value, detail, accent }: StatCardProps) {
  return (
    <div className={`stat-card stat-card--${accent}`}>
      <dt>{label}</dt>
      <dd>{value}<small>{detail}</small></dd>
    </div>
  );
}
