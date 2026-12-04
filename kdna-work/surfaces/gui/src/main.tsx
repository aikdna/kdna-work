import React, { useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { Landing } from "./components/Landing";
import { initTheme } from "./theme";
import { initI18n } from "./i18n";
import { platformOS } from "./tauri";
import "./tailwind.css";
import "./styles.css";
import "./styles/primitives.css";

/** Narrative surfaces mount on this hash only, so the app at "/" (and the
 *  hermetic e2e suite that visits "/") is unchanged. */
export const LANDING_HASH = "#/landing";

function currentHash(): string {
  return window.location.hash;
}

/** Root switch: landing page vs. the workspace app. Tracks hashchange so they
 *  can be swapped live without a reload. "/" and every other hash stay the
 *  workspace app. */
function Root() {
  const [hash, setHash] = useState(currentHash);
  useEffect(() => {
    const onHash = () => setHash(currentHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  if (hash === LANDING_HASH) return <Landing />;
  return <App />;
}

initTheme();
initI18n();
// Platform hook for CSS (html[data-platform="windows"] scrollbar styling etc.).
document.documentElement.dataset.platform = platformOS();

// A file dropped OUTSIDE a drop target (the composer) must never navigate the webview to the
// file itself — the browser/WKWebView default. Drop targets stopPropagation-free preventDefault
// in their own handlers; these guards only catch the misses. (The desktop shell disables Tauri's
// native drag-drop interception so HTML5 drag events reach the DOM at all — see lib.rs.)
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => e.preventDefault());

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);
