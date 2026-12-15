import NotificationViewport from "./Notifications";
import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import AppErrorBoundary from "./AppErrorBoundary";
import { ConfirmDialogProvider } from "./ConfirmDialog";
import { TenantBrandProvider } from "./TenantBrand";
import "./style.css";
import "./worktable.css";
import "./studio.css";
import "./workbench-home.css";
import "./showcase.css";
import "./layout-system.css";
import "./settings.css";
import "./unified-theme.css";

document.documentElement.dataset.theme = "dark";

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <AppErrorBoundary>
      <TenantBrandProvider><ConfirmDialogProvider><App /><NotificationViewport /></ConfirmDialogProvider></TenantBrandProvider>
    </AppErrorBoundary>
  </React.StrictMode>,
);
