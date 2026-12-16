import Logo from "./Logo";

/** Shown until the backend answers; `problem` is set once it has taken unusually long. */
export default function StartupScreen({ problem = "" }: { problem?: string }) {
  return <div className="startup-screen" role="status">
    <span className="startup-logo"><Logo size={64} /></span>
    <p className="muted">Starting TerraPulse…</p>
    {problem && <p className="startup-help muted">The backend is taking longer than usual ({problem}). Check the “TerraPulse Backend” window for errors, or start it with <code>scripts\start-backend.ps1</code>. This page opens by itself once the backend is ready.</p>}
  </div>;
}
