import RuntimeUpdateNotice from "./components/RuntimeUpdateNotice";
import ErrorBoundary from "./components/ErrorBoundary";
import React from "react";
import ReactDOM from "react-dom/client";
import Application from "./Application";
import { installClientErrorReporter } from "./lib/clientErrorReporter";
import { installUuidPolyfill } from "./lib/uuidPolyfill";

// LAN http is not a secure context, so crypto.randomUUID is absent there.
// Install the fallback before any component renders (Application calls it in
// a top-level useState initializer).
installUuidPolyfill();

import "./styles.css";
import "./styles/client.css";
import "./styles/studio-client.css";
import "./styles/gate.css";
import "./styles/service-page.css";

const disposeErrorReporter = installClientErrorReporter();
if (import.meta.hot) import.meta.hot.dispose(() => disposeErrorReporter());

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary label="应用外壳">
      <RuntimeUpdateNotice />
      <Application />
    </ErrorBoundary>
  </React.StrictMode>,
);
