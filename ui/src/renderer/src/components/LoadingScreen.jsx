// Shown once, while the app starts (not on wake). Layers from back to front:
//   particles (the orb itself, spread out; see App.jsx) → rings → lightning →
//   the figure (one picture, soft edges) → eye glow → the text boxes.
// Everything but the figure is drawn here. It is only a picture of the start-up:
// nothing in DAS waits for it.

import Checklist from '../loading/Checklist'
import Lightning from '../loading/Lightning'
import BrainArt from '../loading/BrainArt'
import OrbRings from './OrbRings'
import figure from '../assets/das-figure.webp'

function Frame() {
  // The angled outline around the screen. It stretches with the window.
  return (
    <svg className="loading-frame" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      <path d="M 2 8 L 4 3 H 26 L 28 1.5 M 72 1.5 L 74 3 H 96 L 98 8 V 40 L 99 43 V 70" />
      <path d="M 2 8 V 40 L 1 43 V 70 L 2 73 V 94 L 4.5 98 H 33 L 35 95.5" />
      <path d="M 99 70 L 98 73 V 94 L 95.5 98 H 67 L 65 95.5" />
      <path className="thick" d="M 2 12 V 30 M 98 12 V 30 M 5 98 H 16 M 84 98 H 95" />
    </svg>
  )
}

export default function LoadingScreen({ view, leaving, reduced, visible }) {
  const { steps, percent, title, subtitle, problem } = view

  return (
    <div className={`loading ${leaving ? 'leaving' : ''} ${problem ? 'problem' : ''}`}>
      <Frame />

      <div className="loading-figure">
        <div className="loading-rings">
          <OrbRings state="listening" label={false} />
        </div>
        {!reduced && <Lightning running={visible && !leaving && !problem} />}
        <img src={figure} alt="" draggable="false" />
        <span className="eye eye-left" />
        <span className="eye eye-right" />
      </div>

      <section className="loading-box loading-name">
        <BrainArt />
        <div>
          <strong>
            SAHAYI · <span lang="ml">സഹായി</span>
          </strong>
          <span>AI ASSISTANT</span>
          <span>{problem ? 'NOT RUNNING' : 'BOOTING…'}</span>
        </div>
      </section>

      <section className="loading-box loading-steps" aria-label="Startup steps">
        <Checklist steps={steps} />
      </section>

      <section className="loading-progress">
        <h1>{title}</h1>
        <p role="status">{subtitle}</p>
        <div className="progress-line">
          <span
            className="progress"
            role="progressbar"
            aria-valuemin="0"
            aria-valuemax="100"
            aria-valuenow={percent}
          >
            <span style={{ width: `${percent}%` }} />
          </span>
          <strong>{percent}%</strong>
        </div>
        {problem ? (
          <button type="button" className="open-logs" onClick={() => window.das.openLogs()}>
            Open log folder
          </button>
        ) : (
          <div className="dots" aria-hidden="true">
            <i />
            <i />
            <i />
            <i />
            <i />
          </div>
        )}
      </section>

      <footer className="loading-footer">POWERED BY ARTIFICIAL INTELLIGENCE</footer>
    </div>
  )
}
