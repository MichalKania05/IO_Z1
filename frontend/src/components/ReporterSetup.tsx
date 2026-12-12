import { useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "../services/api";

interface ReporterSetupProps {
  token: string;
  onReporterChange: (reporterId: string) => void;
}

export default function ReporterSetup({ token, onReporterChange }: ReporterSetupProps) {
  const [reporterId, setReporterId] = useState("");
  const [consent, setConsent] = useState("");
  const [photo, setPhoto] = useState<File | null>(null);
  const [voice, setVoice] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessage("");
    if (!photo && !voice) {
      setError("Wybierz zdjęcie lub próbkę głosu.");
      return;
    }
    const form = event.currentTarget;
    setBusy(true);
    try {
      if (photo) {
        await api.uploadReporterReference(token, reporterId, photo, consent.trim());
        setPhoto(null);
        const input = form.elements.namedItem("reporter-photo");
        if (input instanceof HTMLInputElement) input.value = "";
        onReporterChange(reporterId);
        setMessage("Zdjęcie wzorcowe zapisane.");
      }
      if (voice) {
        await api.uploadReporterReference(token, reporterId, voice, consent.trim(), "voice-reference");
        setVoice(null);
        const input = form.elements.namedItem("reporter-voice");
        if (input instanceof HTMLInputElement) input.value = "";
        onReporterChange(reporterId);
        setMessage("Próbka głosu zapisana.");
      }
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Nie udało się zapisać wzorców.");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    setError("");
    try {
      await api.removeReporter(token, reporterId);
      onReporterChange("");
      setMessage("Wzorce reportera usunięte.");
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Nie udało się usunąć wzorców.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" id="reporter" aria-labelledby="reporter-title">
      <div className="panel-heading">
        <h2 id="reporter-title">Wzorce reportera</h2>
        <span className="icon-tile icon-tile--lavender" aria-hidden="true">◎</span>
      </div>
      <p className="panel-description">
        Dodaj zdjęcie jednej osoby i opcjonalną próbkę jej głosu. Wzorce wymagają
        zatwierdzonej zgody i wygasają po restarcie aplikacji.
      </p>
      <form className="stack-form reporter-form" onSubmit={submit}>
        <div className="field">
          <label htmlFor="reporter-id">Identyfikator reportera</label>
          <input id="reporter-id" value={reporterId} maxLength={64} required
            pattern={"[A-Za-z0-9_\\-]+"} onChange={(event) => setReporterId(event.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="consent-id">Identyfikator zatwierdzonej zgody</label>
          <input id="consent-id" value={consent} maxLength={255} required onChange={(event) => setConsent(event.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="reporter-photo">Zdjęcie wzorcowe</label>
          <input id="reporter-photo" name="reporter-photo" type="file" accept="image/jpeg,image/png,image/webp"
            aria-describedby="photo-help" onChange={(event) => setPhoto(event.target.files?.[0] ?? null)} />
          <span id="photo-help" className="field-hint">JPG, PNG lub WebP do 8 MB.</span>
        </div>
        <div className="field">
          <label htmlFor="reporter-voice">Próbka głosu</label>
          <input id="reporter-voice" name="reporter-voice" type="file" accept=".wav,.mp3,.m4a,.mp4,.mov"
            aria-describedby="voice-help" onChange={(event) => setVoice(event.target.files?.[0] ?? null)} />
          <span id="voice-help" className="field-hint">Najlepiej 5–20 sekund mowy wyłącznie reportera.</span>
        </div>
        {error && <p className="form-message form-message--error" role="alert">{error}</p>}
        {message && <p className="form-message form-message--success" role="status">{message}</p>}
        <div className="heading-actions">
          <button className="button button--secondary" type="submit" disabled={busy}>Zapisz wzorce</button>
          <button className="button button--quiet" type="button" disabled={busy || !reporterId}
            onClick={() => void remove()}>Usuń wzorce</button>
        </div>
      </form>
    </section>
  );
}
