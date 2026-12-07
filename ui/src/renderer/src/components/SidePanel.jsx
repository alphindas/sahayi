// Hidden by default: history, approvals, tool calls, latency and frame rate.

import { useEffect, useState } from 'react'
import { AnswerButtons } from './ApprovalBar'

function useFps(liveRef) {
  const [fps, setFps] = useState(liveRef.current.fps)
  useEffect(() => {
    const timer = setInterval(() => setFps(liveRef.current.fps), 500)
    return () => clearInterval(timer)
  }, [liveRef])
  return fps
}

function Section({ title, empty, children }) {
  return (
    <section className="panel-section">
      <h2>{title}</h2>
      {children.length > 0 ? <ul>{children}</ul> : <p className="panel-empty">{empty}</p>}
    </section>
  )
}

function usageRows(usage) {
  if (!usage) return []
  const left =
    usage.remaining === null ? 'set DAS_SARVAM_CREDITS' : `about ₹${usage.remaining} (estimate)`
  return [
    ['Sarvam credits left', left],
    ['Listened today', `${usage.sttSeconds} s`],
    ['Spoken today', `${usage.ttsChars} characters`],
    ...usage.groq.map((row) => [row.model, row.status])
  ]
}

export default function SidePanel({ ui, liveRef, onAnswer, onChoose, onClose }) {
  const fps = useFps(liveRef)
  // Newest first.
  const history = [...ui.history].reverse()
  const toolCalls = [...ui.toolCalls].reverse()
  const approvals = [...ui.approvals].reverse()

  return (
    <aside className="side-panel">
      <div className="panel-header">
        <strong>Activity</strong>
        <span className="fps">{fps} fps</span>
        <button type="button" className="text-button" onClick={onClose}>
          Close
        </button>
      </div>

      <div className="panel-body">
        <Section title="Approvals" empty="Nothing needs your OK.">
          {approvals.map((a) => (
            <li key={a.id} className="approval-row">
              <span>{a.text}</span>
              {a.status === 'pending' ? (
                <span className="approval-buttons small">
                  <AnswerButtons approval={a} onAnswer={onAnswer} onChoose={onChoose} />
                </span>
              ) : (
                <span className={`approval-status ${a.status}`}>{a.status}</span>
              )}
            </li>
          ))}
        </Section>

        <Section title="Usage" empty="Nothing counted yet.">
          {usageRows(ui.usage).map(([label, value]) => (
            <li key={label} className="timing-row">
              <span>{label}</span>
              <span>{value}</span>
            </li>
          ))}
        </Section>

        <Section title="Latency (latest)" empty="No timings yet.">
          {Object.entries(ui.latency).map(([stage, ms]) => (
            <li key={stage} className="timing-row">
              <span>{stage}</span>
              <span>{ms} ms</span>
            </li>
          ))}
        </Section>

        <Section title="Tool calls" empty="No tools used yet.">
          {toolCalls.map((call) => (
            <li key={call.key} className="timing-row">
              <span>{call.name}</span>
              <span>{call.ms} ms</span>
            </li>
          ))}
        </Section>

        <Section title="Conversation" empty="Nothing said yet.">
          {history.map((entry) => (
            <li key={entry.key} className="history-row">
              <span className="caption-name">{entry.who === 'user' ? 'You' : 'Sahayi'}</span>
              <p lang={entry.lang}>{entry.text}</p>
            </li>
          ))}
        </Section>
      </div>
    </aside>
  )
}
