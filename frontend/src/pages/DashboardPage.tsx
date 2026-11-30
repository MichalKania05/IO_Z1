import { useState } from "react";
import ConfigPanel from "../components/ConfigPanel";
import ReporterSetup from "../components/ReporterSetup";
import StatsView from "../components/StatsView";
import StreamPlayer from "../components/StreamPlayer";
import type { MediaResponse } from "../services/api";

interface DashboardPageProps {
  token: string;
  onLogout: () => void;
}

export default function DashboardPage({ token, onLogout }: DashboardPageProps) {
  const [selectedMedia, setSelectedMedia] = useState<MediaResponse | null>(null);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#tresc-glowna">Przejdź do treści głównej</a>
      <aside className="sidebar" aria-label="Nawigacja główna">
        <a className="sidebar-brand" href="#start" aria-label="Pracownia prywatności — strona główna">
          <span className="brand-mark brand-mark--small" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
          <span>
            <strong>pracownia</strong>
            <small>prywatności</small>
          </span>
        </a>

        <p className="sidebar-label">OBSZAR ROBOCZY</p>
        <nav>
          <a className="nav-link is-current" href="#material">
            <span aria-hidden="true">◉</span> Przetwarzanie
          </a>
          <a className="nav-link" href="#konfiguracja">
            <span aria-hidden="true">⚙</span> Reguły
          </a>
          <a className="nav-link" href="#reporter">
            <span aria-hidden="true">◎</span> Reporter
          </a>
          <a className="nav-link" href="#statystyki">
            <span aria-hidden="true">▤</span> Statystyki
          </a>
        </nav>

        <div className="sidebar-bottom">
          <div className="privacy-card">
            <span className="privacy-card-icon" aria-hidden="true">✓</span>
            <strong>Aktywna sesja</strong>
            <p>Połączenie uwierzytelnione.</p>
          </div>
          <button className="logout-button" type="button" onClick={onLogout}>
            <span aria-hidden="true">↪</span> Wyloguj się
          </button>
        </div>
      </aside>

      <main className="main-content" id="tresc-glowna">
        <header className="topbar" id="start">
          <div className="breadcrumb">
            <span>Przestrzeń robocza</span>
            <span aria-hidden="true">/</span>
            <strong>Panel przetwarzania</strong>
          </div>
          <div className="account-chip">
            <span className="account-avatar" aria-hidden="true">U</span>
            <span>Użytkownik</span>
          </div>
        </header>

        <div className="page-content">
          <section className="welcome-row" aria-labelledby="page-title">
            <div>
              <p className="eyebrow">PANEL ROBOCZY / 01</p>
              <h1 id="page-title">Dzień dobry</h1>
              <p className="welcome-copy">
                Zarządzaj materiałami i regułami pseudonimizacji w jednym miejscu.
              </p>
            </div>
            <div className="welcome-decoration" aria-hidden="true">
              <span className="decoration-circle decoration-circle--one" />
              <span className="decoration-circle decoration-circle--two" />
              <span className="decoration-line" />
              <span className="decoration-shield">✓</span>
            </div>
          </section>

          <StreamPlayer token={token} onResultReady={setSelectedMedia} />

          <div className="panel-grid">
            <ConfigPanel token={token} />
            <ReporterSetup token={token} />
          </div>

          <StatsView token={token} selectedMedia={selectedMedia} />
        </div>
        <footer className="page-footer">
          <span>Pracownia prywatności</span>
          <span>Przetwarzaj odpowiedzialnie. Chroń prywatność.</span>
        </footer>
      </main>
    </div>
  );
}
