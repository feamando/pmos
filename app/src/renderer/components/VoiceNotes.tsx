/**
 * VoiceNotes — surfaces Voice Flow state and the latest transcript.
 *
 * Listens for `voice-state` (recording/processing) and `voice-transcript`
 * (latest text, already copied to clipboard by the main process). Renders a
 * compact status pill plus the most recent transcript. Hotkeys: Alt+R start,
 * Alt+S stop (handled globally in the main process).
 */
import { useEffect, useState } from 'react'
import { Mic, Loader2, ClipboardCheck } from 'lucide-react'
import type { VoiceState, VoiceTranscript } from '@shared/types'

export default function VoiceNotes() {
  const [state, setState] = useState<VoiceState>({ recording: false })
  const [latest, setLatest] = useState<VoiceTranscript | null>(null)
  const [justCopied, setJustCopied] = useState(false)

  useEffect(() => {
    // Guard: older preload builds / test mocks may not expose the voice API.
    if (typeof window.api?.onVoiceState !== 'function') return
    window.api.onVoiceState((s) => setState(s))
    window.api.onVoiceTranscript((d) => {
      setLatest(d)
      setJustCopied(true)
      setTimeout(() => setJustCopied(false), 2500)
    })
    return () => {
      window.api.removeVoiceStateListener?.()
      window.api.removeVoiceTranscriptListener?.()
    }
  }, [])

  const pill = (): { color: string; bg: string; label: string; icon: React.ReactNode } => {
    if (state.error) return { color: '#dc2626', bg: '#fef2f2', label: `Error: ${state.error}`, icon: <Mic size={14} /> }
    if (state.recording) return { color: '#16a34a', bg: '#f0fdf4', label: 'Recording… (Alt+S to stop)', icon: <Mic size={14} /> }
    if (state.processing) return { color: '#ca8a04', bg: '#fffbeb', label: 'Transcribing…', icon: <Loader2 size={14} className="spin" /> }
    return { color: '#64748b', bg: '#f8fafc', label: 'Press Alt+R to record a voice note', icon: <Mic size={14} /> }
  }
  const p = pill()

  return (
    <div style={{ marginTop: 16, border: '1px solid #e2e8f0', borderRadius: 10, overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '10px 14px', background: p.bg, color: p.color, fontFamily: "'Source Sans Pro', sans-serif", fontSize: 13, fontWeight: 600 }}>
        {p.icon}
        <span>{p.label}</span>
        {justCopied && (
          <span style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 4, color: '#16a34a', fontSize: 12 }}>
            <ClipboardCheck size={13} /> Copied
          </span>
        )}
      </div>
      {latest && (
        <div style={{ padding: '12px 14px', background: '#fff' }}>
          <div style={{ fontSize: 11, color: '#94a3b8', marginBottom: 4, fontFamily: "'Source Sans Pro', sans-serif" }}>Latest transcript</div>
          <div style={{ fontSize: 14, lineHeight: 1.5, color: '#0f172a', whiteSpace: 'pre-wrap', fontFamily: "'Source Sans Pro', sans-serif" }}>
            {latest.text}
          </div>
        </div>
      )}
      <style>{`.spin{animation:spin 1s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}`}</style>
    </div>
  )
}
