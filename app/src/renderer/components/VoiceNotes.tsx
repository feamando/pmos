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
    // Status colors are semantic; backgrounds are translucent so they read on the dark theme.
    if (state.error) return { color: '#f87171', bg: 'rgba(239,68,68,0.12)', label: `Error: ${state.error}`, icon: <Mic size={14} /> }
    if (state.recording) return { color: '#4ade80', bg: 'rgba(34,197,94,0.12)', label: 'Recording… (Alt+S to stop)', icon: <Mic size={14} /> }
    if (state.processing) return { color: '#fbbf24', bg: 'rgba(202,138,4,0.14)', label: 'Transcribing…', icon: <Loader2 size={14} className="spin" /> }
    return { color: 'var(--text-secondary)', bg: 'var(--bg-muted)', label: 'Press Alt+R to record a voice note', icon: <Mic size={14} /> }
  }
  const p = pill()

  return (
    <div style={{ marginTop: 16, border: '1px solid var(--border)', borderRadius: 10, overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '10px 14px', background: p.bg, color: p.color, fontFamily: "'Krub', sans-serif", fontSize: 13, fontWeight: 600 }}>
        {p.icon}
        <span>{p.label}</span>
        {justCopied && (
          <span style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 4, color: '#4ade80', fontSize: 12 }}>
            <ClipboardCheck size={13} /> Copied
          </span>
        )}
      </div>
      {latest && (
        <div style={{ padding: '12px 14px', background: '#0a1929' }}>
          <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4, fontFamily: "'Krub', sans-serif" }}>Latest transcript</div>
          <div style={{ fontSize: 14, lineHeight: 1.5, color: 'var(--text-primary)', whiteSpace: 'pre-wrap', fontFamily: "'Krub', sans-serif" }}>
            {latest.text}
          </div>
        </div>
      )}
      <style>{`.spin{animation:spin 1s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}`}</style>
    </div>
  )
}
