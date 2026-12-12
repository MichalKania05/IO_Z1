import { useState } from "react";
import type { FormEvent } from "react";
import type { UserCreatedResponse } from "../services/api";
import { api, ApiError } from "../services/api";

interface LoginPageProps {
  onAuthenticated: (token: string) => void;
}

export default function LoginPage({ onAuthenticated }: LoginPageProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [code, setCode] = useState("");
  const [enrollment, setEnrollment] = useState<UserCreatedResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState<"login" | "register">("login");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      if (mode === "register") {
        setEnrollment(await api.register(username.trim(), password));
        setMode("login");
      } else {
        const result = await api.login(username.trim(), password, code);
        onAuthenticated(result.access_token);
      }
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : mode === "register"
            ? "Rejestracja nie powiodła się. Spróbuj ponownie."
            : "Logowanie nie powiodło się. Spróbuj ponownie.",
      );
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="login-shell">
      <a className="skip-link" href="#formularz-logowania">
        Przejdź do formularza logowania
      </a>
      <section className="login-card" aria-labelledby="login-title">
        <div className="brand-mark" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <p className="eyebrow">BEZPIECZNE PRZETWARZANIE MEDIÓW</p>
        <h1 id="login-title">Pracownia prywatności</h1>
        <p className="login-intro">
          {mode === "register"
            ? "Utwórz nowe konto lokalnego użytkownika."
            : "Zaloguj się, aby zarządzać pseudonimizacją i wynikami przetwarzania."}
        </p>

        <form
          id="formularz-logowania"
          className="stack-form"
          onSubmit={handleSubmit}
        >
          <div className="field">
            <label htmlFor="username">Nazwa użytkownika</label>
            <input
              id="username"
              name="username"
              type="text"
              autoComplete="username"
              autoCapitalize="none"
              required
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="password">Hasło</label>
            <input
              id="password"
              name="password"
              type="password"
              autoComplete={mode === "register" ? "new-password" : "current-password"}
              minLength={mode === "register" ? 12 : undefined}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          {mode === "login" && (
            <div className="field">
              <label htmlFor="totp-code">Kod 2FA</label>
              <input id="totp-code" name="totp_code" type="text" inputMode="numeric"
                pattern="[0-9]{6}" maxLength={6} autoComplete="one-time-code"
                required value={code} onChange={(event) => setCode(event.target.value)} />
            </div>
          )}
          {error && (
            <p className="form-message form-message--error" role="alert">
              {error}
            </p>
          )}
          {enrollment && (
            <div className="notice totp-enrollment" role="status">
              <strong>Dodaj konto do aplikacji uwierzytelniającej.</strong>
              <img src={`data:image/svg+xml;base64,${enrollment.totp_qr}`} width={144} height={144}
                alt="Kod QR konfiguracji 2FA" />
              <span>Klucz do ręcznego wpisania</span>
              <code>{enrollment.totp_secret}</code>
            </div>
          )}
          <button className="button button--primary button--wide" disabled={loading}>
            {loading
              ? mode === "register"
                ? "Tworzenie konta…"
                : "Trwa logowanie…"
              : mode === "register"
                ? "Zarejestruj się"
                : "Zaloguj się"}
          </button>
        </form>

        <button
          className="button button--quiet button--wide"
          type="button"
          onClick={() => {
            setMode((current) => current === "login" ? "register" : "login");
            setError("");
            setEnrollment(null);
          }}
          disabled={loading}
        >
          {mode === "login"
            ? "Nie masz konta? Zarejestruj się"
            : "Masz konto? Zaloguj się"}
        </button>

        <p className="security-note">
          <span aria-hidden="true">●</span>
          Logowanie wymaga hasła i kodu jednorazowego.
        </p>
      </section>
      <footer className="login-footer">
        Dostęp tylko dla upoważnionych użytkowników
      </footer>
    </main>
  );
}
