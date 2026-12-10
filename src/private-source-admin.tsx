// Standalone entry for the opt-in private source host. The default app never imports this.
import { createRoot } from "react-dom/client";
import ErrorBoundary from "./components/ErrorBoundary";
import PrivateSourceSession from "./features/PrivateSourceSession";
import "./styles.css";
import "./styles/studio-client.css";
import "./styles/gate.css";

createRoot(document.getElementById("root")!).render(
  <ErrorBoundary label="私有源码管理台">{window.location.pathname === "/admin"
    ? <PrivateSourceSession />
    : <main><p role="status">当前地址不是私有设置入口。</p></main>}</ErrorBoundary>,
);
