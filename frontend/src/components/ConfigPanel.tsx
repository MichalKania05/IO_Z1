import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "../services/api";
import type { Category, ConfigRule } from "../services/api";

interface ConfigPanelProps {
  token: string;
}

const categoryLabels: Record<Category, string> = {
  FACE: "Twarze",
  TXT: "Tekst i tablice",
  VOICE: "Głos",
};

function retentionLabel(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  if (seconds % 86400 === 0) return `${seconds / 86400} dni`;
  if (seconds % 3600 === 0) return `${seconds / 3600} godz.`;
  return `${Math.floor(seconds / 60)} min`;
}

export default function ConfigPanel({ token }: ConfigPanelProps) {
  const [rules, setRules] = useState<ConfigRule[]>([]);
  const [category, setCategory] = useState<Category>("FACE");
  const [name, setName] = useState("Reguła pseudonimizacji");
  const [retention, setRetention] = useState(86400);
  const [enabled, setEnabled] = useState(true);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [deletingRuleId, setDeletingRuleId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    api
      .getRules(token)
      .then((result) => {
        if (active) setRules(result);
      })
      .catch((caught: unknown) => {
        if (active) {
          setError(
            caught instanceof ApiError
              ? caught.message
              : "Nie udało się pobrać reguł.",
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token]);

  const selectedRule = rules.find((rule) => rule.category === category);

  function chooseCategory(next: Category) {
    setCategory(next);
    const rule = rules.find((item) => item.category === next);
    if (rule) {
      setName(rule.name);
      setRetention(rule.retention_seconds);
      setEnabled(rule.enabled);
    } else {
      setName(`Reguła: ${categoryLabels[next]}`);
      setRetention(86400);
      setEnabled(true);
    }
    setMessage("");
    setError("");
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessage("");
    setSaving(true);
    try {
      const saved = await api.saveRule(
        token,
        {
          name: name.trim(),
          category,
          retention_seconds: retention,
          enabled,
        },
        selectedRule?.id,
      );
      setRules((current) =>
        [...current.filter((rule) => rule.id !== saved.id), saved].sort(
          (left, right) => left.category.localeCompare(right.category),
        ),
      );
      setMessage(`Zapisano regułę „${saved.name}”.`);
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się zapisać reguły.",
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(rule: ConfigRule) {
    if (!window.confirm(`Czy na pewno usunąć regułę „${rule.name}”?`)) return;

    setError("");
    setMessage("");
    setDeletingRuleId(rule.id);
    try {
      await api.deleteRule(token, rule.id);
      setRules((current) => current.filter((item) => item.id !== rule.id));
      if (rule.category === category) {
        setName(`Reguła: ${categoryLabels[rule.category]}`);
        setRetention(86400);
        setEnabled(true);
      }
      setMessage(`Usunięto regułę „${rule.name}”.`);
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Nie udało się usunąć reguły.",
      );
    } finally {
      setDeletingRuleId(null);
    }
  }

  return (
    <section className="panel" id="konfiguracja" aria-labelledby="config-title">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">ZASADY PRZETWARZANIA</p>
          <h2 id="config-title">Konfiguracja reguł</h2>
        </div>
        <span className="icon-tile" aria-hidden="true">⚙</span>
      </div>
      <p className="panel-description">
        Wybierz kategorię i określ, jak długo przechowywać plik oraz dane
        potrzebne do odwrócenia pseudonimizacji.
      </p>

      <div className="category-tabs" role="group" aria-label="Kategoria danych">
        {(["FACE", "TXT", "VOICE"] as const).map((item) => (
          <button
            className={`category-tab${category === item ? " is-active" : ""}`}
            key={item}
            type="button"
            aria-pressed={category === item}
            onClick={() => chooseCategory(item)}
          >
            <span className="category-code">{item}</span>
            <span>{categoryLabels[item]}</span>
          </button>
        ))}
      </div>

      <form className="stack-form config-form" onSubmit={handleSubmit}>
        <div className="field">
          <label htmlFor="rule-name">Nazwa reguły</label>
          <input
            id="rule-name"
            value={name}
            maxLength={120}
            required
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="retention-seconds">Czas retencji</label>
          <div className="input-with-suffix">
            <input
              id="retention-seconds"
              type="number"
              min={5}
              max={604800}
              step={1}
              required
              value={retention}
              aria-describedby="retention-help"
              onChange={(event) => setRetention(Number(event.target.value))}
            />
            <span aria-hidden="true">sekund</span>
          </div>
          <span id="retention-help" className="field-hint">
            Od 5 sekund do 7 dni. Obecnie: {retentionLabel(retention)}.
          </span>
        </div>
        <label className="switch-row">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          <span className="switch-control" aria-hidden="true" />
          <span>
            <strong>Reguła aktywna</strong>
            <small>Aktywne reguły są stosowane przy nowym przetwarzaniu.</small>
          </span>
        </label>

        {error && <p className="form-message form-message--error" role="alert">{error}</p>}
        {message && <p className="form-message form-message--success" role="status">{message}</p>}
        <button
          className="button button--primary"
          type="submit"
          disabled={loading || saving}
        >
          {saving ? "Zapisywanie…" : selectedRule ? "Zapisz zmiany" : "Dodaj regułę"}
        </button>
      </form>

      <div className="rule-list" aria-live="polite">
        <h3>Skonfigurowane reguły</h3>
        {loading ? (
          <p className="muted">Wczytywanie reguł…</p>
        ) : rules.length === 0 ? (
          <p className="muted">Nie dodano jeszcze żadnych reguł.</p>
        ) : (
          <ul>
            {rules.map((rule) => (
              <li key={rule.id}>
                <span>
                  <strong>{categoryLabels[rule.category]}</strong>
                  <small>{rule.name}</small>
                </span>
                <span className="rule-meta">
                  {retentionLabel(rule.retention_seconds)}
                  <span className={rule.enabled ? "status-dot is-on" : "status-dot"} aria-hidden="true" />
                  <span className="visually-hidden">
                    {rule.enabled ? "Aktywna" : "Nieaktywna"}
                  </span>
                </span>
                <button
                  className="button button--quiet rule-delete"
                  type="button"
                  disabled={deletingRuleId !== null}
                  aria-label={`Usuń regułę ${rule.name}`}
                  onClick={() => void handleDelete(rule)}
                >
                  {deletingRuleId === rule.id ? "Usuwanie…" : "Usuń"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
