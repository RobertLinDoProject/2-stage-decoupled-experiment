import React from "react";
import ReactDOM from "react-dom/client";
import { CssBaseline, ThemeProvider } from "@mui/material";

import { App } from "./app/App";
import FaultAttributionPage from "./app/FaultAttributionPage";
import LanguageSwitcher from "./app/LanguageSwitcher";
import PaperResultsPage from "./app/PaperResultsPage";
import { useLanguage } from "./i18n";
import { theme } from "./theme/theme";
import "./styles.css";

function RootPage() {
  useLanguage();
  const page = window.location.pathname === "/fault-attribution"
    ? <FaultAttributionPage />
    : window.location.pathname === "/paper-results"
      ? <PaperResultsPage />
      : <App />;
  return <>
    <LanguageSwitcher />
    {page}
  </>;
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <RootPage />
    </ThemeProvider>
  </React.StrictMode>
);
