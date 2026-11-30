import { useState } from "react";
import DashboardPage from "./pages/DashboardPage";
import LoginPage from "./components/LoginPage";

export default function App() {
  const [token, setToken] = useState<string | null>(null);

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
