// Custom title bar (the window has no Windows frame). Dragging it moves the window.
// In the dashboard layout it also holds the status chips.

import TopChips from '../panels/TopChips'

const SMALLER = 'M3 5h18v14H3z M13 11h6v6h-6z' // switch to the compact window
const BIGGER = 'M3 5h18v14H3z M8 5v14 M16 5v14' // switch to the dashboard

function IconButton({ label, path, active, badge, onClick, className = '' }) {
  return (
    <button
      type="button"
      className={`icon-button ${active ? 'active' : ''} ${className}`}
      title={label}
      aria-label={label}
      onClick={onClick}
    >
      <svg viewBox="0 0 24 24" width="16" height="16">
        <path d={path} />
      </svg>
      {badge > 0 && <span className="badge">{badge}</span>}
    </button>
  )
}

export default function TitleBar({ demo, openPanel, waitingCount, onToggle, wide, chips }) {
  return (
    <header className="title-bar">
      <span className="brand">SAHAYI</span>
      {demo && <span className="demo-badge">DEMO</span>}
      <span className="spacer" />
      {wide && <TopChips chips={chips} />}
      {wide && <span className="spacer" />}
      <IconButton
        label={wide ? 'Compact window' : 'Dashboard'}
        path={wide ? SMALLER : BIGGER}
        onClick={() => window.das.setSetting('windowMode', wide ? 'compact' : 'dashboard')}
      />
      <IconButton
        label="Activity"
        path="M4 6h16 M4 12h16 M4 18h10"
        active={openPanel === 'activity'}
        badge={waitingCount}
        onClick={() => onToggle('activity')}
      />
      <IconButton
        label="Settings"
        path="M4 7h9 M17 7h3 M15 4v6 M4 17h3 M11 17h9 M9 14v6"
        active={openPanel === 'settings'}
        onClick={() => onToggle('settings')}
      />
      <IconButton label="Minimize" path="M6 12h12" onClick={() => window.das.minimize()} />
      <IconButton
        label="Hide to tray"
        path="M7 7l10 10 M17 7L7 17"
        className="close"
        onClick={() => window.das.close()}
      />
    </header>
  )
}
