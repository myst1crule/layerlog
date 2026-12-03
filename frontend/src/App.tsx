import { useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { Icon } from "./components/Icon";
import { useLive } from "./live";
import ComparePage from "./pages/Compare";
import Dashboard from "./pages/Dashboard";
import DuplicatesPage from "./pages/Duplicates";
import JobDetailPage from "./pages/JobDetail";
import JobsPage from "./pages/Jobs";
import LibraryPage from "./pages/Library";
import PrintersPage from "./pages/Printers";
import ProjectDetailPage from "./pages/ProjectDetail";
import ProjectsPage from "./pages/Projects";
import SettingsPage from "./pages/Settings";
import StatsPage from "./pages/Stats";

const NAV = [
  { to: "/", label: "Dashboard", icon: "dashboard", end: true },
  { to: "/library", label: "Library", icon: "folder" },
  { to: "/jobs", label: "Print history", icon: "history" },
  { to: "/projects", label: "Projects", icon: "projects" },
  { to: "/stats", label: "Statistics", icon: "stats" },
  { to: "/printers", label: "Printers", icon: "printer" },
  { to: "/settings", label: "Settings", icon: "sliders" },
];

function ThemeToggle() {
  const [theme, setTheme] = useState<string>(() => document.documentElement.dataset.theme ?? "system");
  const next = theme === "system" ? "dark" : theme === "dark" ? "light" : "system";
  return (
    <button
      className="btn btn-sm btn-ghost"
      onClick={() => {
        if (next === "system") delete document.documentElement.dataset.theme;
        else document.documentElement.dataset.theme = next;
        try {
          if (next === "system") window.localStorage.removeItem("layerlog.theme");
          else window.localStorage.setItem("layerlog.theme", next);
        } catch {
          /* storage unavailable */
        }
        setTheme(next);
      }}
      title="Switch theme"
    >
      Theme: {theme}
    </button>
  );
}

function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden>
      <span />
      <span />
      <span />
    </span>
  );
}

export default function App() {
  const { printers, connected } = useLive();
  const [open, setOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setOpen(false), [location.pathname]);
  const printing = Object.values(printers).filter((p) => p.state === "printing" || p.state === "paused").length;

  return (
    <div className="app">
      <div className="mobile-bar">
        <button className="icon-btn" onClick={() => setOpen(true)} aria-label="Open menu">
          <Icon name="menu" />
        </button>
        <span className="brand" style={{ padding: 0 }}>
          <BrandMark /> Layerlog
        </span>
      </div>
      <nav className={`sidebar ${open ? "open" : ""}`}>
        <div className="brand">
          <BrandMark /> Layerlog
        </div>
        {NAV.map((item) => (
          <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}>
            <Icon name={item.icon} />
            {item.label}
            {item.to === "/" && printing > 0 && <span className="nav-count">{printing}</span>}
          </NavLink>
        ))}
        <div className="sidebar-foot">
          <span className="row">
            <span className={`dot ${connected ? "dot-success" : "dot-error"}`} />
            {connected ? "Live updates on" : "Reconnecting…"}
          </span>
          <ThemeToggle />
        </div>
      </nav>
      {open && <div className="modal-backdrop" style={{ zIndex: 45 }} onClick={() => setOpen(false)} />}
      <main className="main">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/library" element={<LibraryPage />} />
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/jobs/:id" element={<JobDetailPage />} />
          <Route path="/compare" element={<ComparePage />} />
          <Route path="/projects" element={<ProjectsPage />} />
          <Route path="/projects/:id" element={<ProjectDetailPage />} />
          <Route path="/stats" element={<StatsPage />} />
          <Route path="/printers" element={<PrintersPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/duplicates" element={<DuplicatesPage />} />
          <Route path="*" element={<div className="page"><h1>Not found</h1></div>} />
        </Routes>
      </main>
    </div>
  );
}
