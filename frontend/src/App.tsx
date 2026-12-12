import { useEffect, useState } from "react";
import DashboardPage from "./pages/DashboardPage";
import LoginPage from "./components/LoginPage";

export default function App() {
  const [token, setToken] = useState<string | null>(null);
  useEffect(() => {
    const onExpired = () => setToken(null);
    window.addEventListener("session-expired", onExpired);
    return () => window.removeEventListener("session-expired", onExpired);
  }, []);

  if (!token) {
    return <LoginPage onAuthenticated={setToken} />;
  }

  return (
    <DashboardPage
      token={token}
      onLogout={() => setToken(null)}
    />
  );
}
