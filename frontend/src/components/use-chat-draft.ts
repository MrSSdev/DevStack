import { useLayoutEffect, useRef, useState } from 'react'

type ChatTarget = { project: string; session: string; model: string }
type Submission = ChatTarget & { prompt: string }

// An undefined scope means the current read is unconfirmed. Keep the draft
// through that read, but only allow sending with a confirmed context.
export function useChatDraft(scope: string | null | undefined, target?: ChatTarget) {
  const [draft, setDraft] = useState({ scope, version: 0, prompt: '' })
  if (scope !== undefined && draft.scope !== scope) {
    setDraft({ scope, version: draft.version + 1, prompt: '' })
  }

  const prompt = draft.scope === scope ? draft.prompt : ''
  const submission = target && prompt.trim() ? { ...target, prompt } : undefined
  const committed = useRef<Submission | undefined>(undefined)
  useLayoutEffect(() => {
    committed.current = submission
    return () => { committed.current = undefined }
  }, [submission])

  function edit(prompt: string) {
    setDraft(current => current.version === draft.version ? { ...current, prompt } : current)
  }

  function takeSubmission() {
    // Reject an event from an older render, including a return to the same scope.
    if (!submission || committed.current !== submission) return
    committed.current = undefined
    return submission
  }

  function invalidateSubmission() {
    committed.current = undefined
  }

  return { prompt, edit, canSubmit: !!submission, takeSubmission, invalidateSubmission }
}
