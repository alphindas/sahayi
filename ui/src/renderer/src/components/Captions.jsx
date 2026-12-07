// Live captions: what you said, and what DAS is replying.

import { useEffect, useRef } from 'react'

// The latest thing you said, plus DAS's reply to it (if it has started).
function currentTurn(history) {
  const lastUser = history.findLastIndex((entry) => entry.who === 'user')
  const reply = history.slice(lastUser + 1).findLast((entry) => entry.who === 'das')
  return { user: history[lastUser], reply }
}

function Caption({ entry, name }) {
  return (
    <div className={`caption caption-${entry.who}`}>
      <span className="caption-name">{name}</span>
      <p lang={entry.lang}>{entry.text}</p>
    </div>
  )
}

export default function Captions({ history, errorMessage, followUp }) {
  const boxRef = useRef(null)
  const { user, reply } = currentTurn(history)

  // Keep the newest words in view when a caption is long.
  useEffect(() => {
    boxRef.current.scrollTop = boxRef.current.scrollHeight
  }, [history, errorMessage, followUp])

  return (
    <section className="captions" ref={boxRef} aria-live="polite">
      {user && <Caption key={user.key} entry={user} name="You" />}
      {reply && <Caption key={reply.key} entry={reply} name="Sahayi" />}
      {errorMessage && <p className="caption-error">{errorMessage}</p>}
      {followUp && <p className="caption-hint">Listening… say “thank you” to finish.</p>}
    </section>
  )
}
