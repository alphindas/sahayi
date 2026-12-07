// Type to DAS instead of talking. The global hotkey puts the cursor here; Esc hides DAS.

import { useEffect, useRef, useState } from 'react'

const MAX_CHARS = 2000 // the backend refuses longer text

export default function TextInput({ connected, onSend }) {
  const [text, setText] = useState('')
  const inputRef = useRef(null)

  useEffect(() => window.das.onFocusInput(() => inputRef.current?.focus()), [])

  function submit(event) {
    event.preventDefault()
    const request = text.trim()
    // The text stays in the box if it could not be sent.
    if (request && connected && onSend(request)) setText('')
  }

  function onKeyDown(event) {
    if (event.key === 'Escape') {
      event.stopPropagation()
      window.das.close() // closing hides Sahayi to the tray
    } else if (event.key === 'Enter' && event.nativeEvent.isComposing) {
      event.preventDefault() // an input method is still building the word
    }
  }

  return (
    <form className="text-input" onSubmit={submit}>
      <input
        ref={inputRef}
        type="text"
        value={text}
        maxLength={MAX_CHARS}
        placeholder={connected ? 'Type to Sahayi…' : 'Sahayi is not connected'}
        aria-label="Type to Sahayi"
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
      />
    </form>
  )
}
