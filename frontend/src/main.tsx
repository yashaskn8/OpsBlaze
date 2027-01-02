import { lazy, Suspense, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
import { isPublicTour, publicHeroImage } from "./publicRoute";

// Route-specific chunks avoid loading the operational console's styles,
// network code or authorization modules for a public product tour.
const OpsLanding = lazy(() => import("./OpsLanding"));
const WorkbenchApp = lazy(() => import("./WorkbenchApp"));

function Root() {
  const readTour = () => isPublicTour(window.location.pathname, window.location.hash, window.location.search);
  const [tour, setTour] = useState(readTour);
  useEffect(() => {
    const onLocation = () => setTour(readTour());
    window.addEventListener("hashchange", onLocation);
    window.addEventListener("popstate", onLocation);
    onLocation();
    return () => {
      window.removeEventListener("hashchange", onLocation);
      window.removeEventListener("popstate", onLocation);
    };
  }, []);
  return tour ? <Suspense fallback={<main className="ops-tour-loading" role="status">Opening OpsBlaze product tour…</main>}><OpsLanding workspaceHref="#operations-overview" /></Suspense> : <Suspense fallback={<main className="ops-tour-loading" role="status">Opening OpsBlaze workbench…</main>}><WorkbenchApp /></Suspense>;
}

// Start the LCP image request before the lazy tour module arrives. Never preload
// decorative marketing imagery in an authenticated operational session.
if (isPublicTour(window.location.pathname, window.location.hash, window.location.search)) {
  const hero = publicHeroImage(import.meta.env.BASE_URL);
  const link = document.createElement("link");
  link.rel = "preload";
  link.as = "image";
  link.href = hero.full;
  link.imageSrcset = hero.srcSet;
  link.imageSizes = hero.sizes;
  link.fetchPriority = "high";
  document.head.appendChild(link);
}

createRoot(document.getElementById("root")!).render(<Root />);
