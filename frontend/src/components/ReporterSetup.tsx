import { useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "../services/api";

interface ReporterSetupProps {
  token: string;
}

export default function ReporterSetup({ token }: ReporterSetupProps) {
  const [reporterId, setReporterId] = useState("");
  const [consentRecordId, setConsentRecordId] = useState("");
  const [photo, setPhoto] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessage("");
    if (!photo) {
      setError("Wybierz zdjęcie wzorcowe reportera.");
      return;
    }
    if (photo.size > 20 * 1024 * 1024) {
      setError("Zdjęcie przekracza limit 20 MB.");
      return;
    }
    setBusy(true);
    try {
      const result = await api.uploadReporterReference(
        token,
        reporterId.trim(),
        photo,
        consentRecordId.trim(),
      );
      setMessage(
        `Wzorzec ${result.reporter_id} zarejestrowano w pamięci bieżącego procesu.`,
      );
      setPhoto(null);
      const input = document.getElementById("reporter-photo");
      if (input instanceof HTMLInputElement) input.value = "";
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się zarejestrować reportera.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" id="reporter" aria-labelledby="reporter-title">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">WYJĄTEK DLA REPORTERA</p>
          <h2 id="reporter-title">Zdjęcie wzorcowe</h2>
        </div>
        <span className="icon-tile icon-tile--lavender" aria-hidden="true">◎</span>
      </div>
      <p className="panel-description">
        Wzorzec pomaga odróżnić reportera od osób trzecich. Zdjęcie jest
        przetwarzane przez serwer i nie jest zapisywane jako plik.
      </p>

      <div className="notice notice--warning" role="note">
        <strong>Ważne:</strong> rejestr wymaga potwierdzenia aktualnej zgody przez
        skonfigurowany serwer. Wzorce są przechowywane tylko w pamięci procesu;
        znikną po jego restarcie.
      </div>

      <form className="stack-form reporter-form" onSubmit={handleSubmit}>
        <div className="field">
          <label htmlFor="reporter-id">Identyfikator reportera</label>
          <input
            id="reporter-id"
            value={reporterId}
            maxLength={120}
            required
            autoComplete="off"
            onChange={(event) => setReporterId(event.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="consent-id">Identyfikator potwierdzonej zgody</label>
          <input
            id="consent-id"
            value={consentRecordId}
            maxLength={255}
            required
            autoComplete="off"
            onChange={(event) => setConsentRecordId(event.target.value)}
          />
          <span className="field-hint">
            Samo zaznaczenie zgody w formularzu nie zastępuje jej weryfikacji.
          </span>
        </div>
        <div className="field">
          <label htmlFor="reporter-photo">Zdjęcie reportera</label>
          <input
            id="reporter-photo"
            type="file"
            accept="image/jpeg,image/png,image/webp"
            aria-describedby="photo-help"
            required
            onChange={(event) => setPhoto(event.target.files?.[0] ?? null)}
          />
          <span id="photo-help" className="field-hint">
            JPG, PNG lub WebP; maksymalnie 20 MB.
          </span>
        </div>
        {error && <p className="form-message form-message--error" role="alert">{error}</p>}
        {message && <p className="form-message form-message--success" role="status">{message}</p>}
        <button className="button button--secondary" type="submit" disabled={busy}>
          {busy ? "Weryfikowanie zgody…" : "Zarejestruj wzorzec"}
        </button>
      </form>
    </section>
  );
}
