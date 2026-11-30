import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../services/api";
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

  async function exportCsv() {
    setExporting(true);
    try {
      const blob = await api.downloadGlobalCsv(token);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "raport-globalny.csv";
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (caught) {
      const message =
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się wyeksportować raportu.";
      if (selectedMedia) setMediaError(message);
      else setGlobalError(message);
    } finally {
      setExporting(false);
    }
  }

  const currentReport = selectedMedia ? mediaReport : globalReport;
  const currentError = selectedMedia ? mediaError : globalError;
  const reportName = selectedMedia
    ? selectedMedia.original_filename
    : "Cały system";

  return (
    <section className="panel stats-panel" id="statystyki" aria-labelledby="stats-title">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">PODSUMOWANIE OPERACYJNE</p>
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

      <div className="stats-scope" role="status" aria-live="polite">
        <span className="scope-dot" aria-hidden="true" />
        {selectedMedia
          ? `Wybrany materiał: ${selectedMedia.original_filename}`
          : "Widok globalny"}
      </div>

      {currentError && (
        <div className="notice notice--error" role="alert">
          {currentError}
          <p>
            Dostęp globalny może wymagać uprawnienia administratora; metryki
            pojedynczego pliku wymagają uprawnienia do odczytu statystyk.
          </p>
        </div>
      )}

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
              label="Zmodyfikowane słowa"
              value={currentReport.removed_words.toLocaleString("pl-PL")}
              detail="Łączna liczba słów zmienionych w przetwarzaniu"
              accent="lavender"
            />
            <StatCard
              label="Czas przetwarzania"
              value={formatDuration(currentReport.processing_seconds)}
              detail={`${currentReport.processing_runs.toLocaleString("pl-PL")} przebiegów`}
              accent="mint"
            />
            <StatCard
              label="Przetworzone dane"
              value={formatBytes(currentReport.bytes_processed)}
              detail="Suma rozmiaru przetworzonych materiałów"
              accent="peach"
            />
            <StatCard
              label="Średnia przepustowość"
              value={`${formatBytes(currentReport.throughput_bytes_per_second)}/s`}
              detail="Ilość danych na sekundę przetwarzania"
              accent="blue"
            />
          </dl>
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
      <dd>{value}</dd>
      <span>{detail}</span>
    </div>
  );
}
