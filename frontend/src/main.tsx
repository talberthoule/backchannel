import React from "react";
import ReactDOM from "react-dom/client";
import "@fontsource-variable/inter";
import { languageReady } from "./i18n";
import App from "./App";
import { ConfirmProvider } from "./components/ConfirmProvider";
import "./index.css";

// Remove chat text left by older builds. Storage can be disabled.
try {
  for (const key of Object.keys(window.sessionStorage)) {
    if (key.startsWith("backchannel:meeting-chat:")) window.sessionStorage.removeItem(key);
  }
} catch { /* No browser storage is required. */ }

void languageReady.then(() => ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfirmProvider>
      <App />
    </ConfirmProvider>
  </React.StrictMode>
));
