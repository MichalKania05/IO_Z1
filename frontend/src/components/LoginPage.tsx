import { useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "../services/api";

interface LoginPageProps {
  onAuthenticated: (token: string) => void;
}

export default function LoginPage({ onAuthenticated }: LoginPageProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState<"login" | "register">("login");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSuccess("");
    setLoading(true);
    try {
      if (mode === "register") {
        await api.register(username.trim(), password);
        setSuccess("Konto utworzone. Możesz się teraz zalogować.");
        setMode("login");
      } else {
        const result = await api.login(username.trim(), password);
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
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          {error && (
            <p className="form-message form-message--error" role="alert">
              {error}
            </p>
          )}
          {success && (
            <p className="form-message form-message--success" role="status">
              {success}
            </p>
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
            setSuccess("");
          }}
          disabled={loading}
        >
          {mode === "login"
            ? "Nie masz konta? Zarejestruj się"
            : "Masz konto? Zaloguj się"}
        </button>

        <p className="security-note">
          <span aria-hidden="true">●</span>
          Sesja wymaga hasła.
        </p>
      </section>
      <footer className="login-footer">
        Dostęp tylko dla upoważnionych użytkowników
      </footer>
    </main>
  );
}
