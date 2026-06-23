import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import VoiceNotes from '../../src/renderer/components/VoiceNotes'
import type { VoiceState, VoiceTranscript } from '../../src/shared/types'

// Capture the callbacks the component registers so tests can drive events.
let stateCb: ((s: VoiceState) => void) | null = null
let transcriptCb: ((d: VoiceTranscript) => void) | null = null

beforeEach(() => {
  stateCb = null
  transcriptCb = null
  ;(window as any).api = {
    onVoiceState: (cb: (s: VoiceState) => void) => { stateCb = cb },
    removeVoiceStateListener: vi.fn(),
    onVoiceTranscript: (cb: (d: VoiceTranscript) => void) => { transcriptCb = cb },
    removeVoiceTranscriptListener: vi.fn(),
  }
})

describe('VoiceNotes', () => {
  it('shows the idle prompt by default', () => {
    render(<VoiceNotes />)
    expect(screen.getByText(/Press Alt\+R to record/i)).toBeDefined()
  })

  it('reflects recording state', () => {
    render(<VoiceNotes />)
    act(() => stateCb?.({ recording: true }))
    expect(screen.getByText(/Recording/i)).toBeDefined()
    expect(screen.getByText(/Alt\+S to stop/i)).toBeDefined()
  })

  it('reflects processing state', () => {
    render(<VoiceNotes />)
    act(() => stateCb?.({ recording: false, processing: true }))
    expect(screen.getByText(/Transcribing/i)).toBeDefined()
  })

  it('surfaces errors', () => {
    render(<VoiceNotes />)
    act(() => stateCb?.({ recording: false, error: 'mic error' }))
    expect(screen.getByText(/Error: mic error/i)).toBeDefined()
  })

  it('renders the latest transcript and a copied indicator', () => {
    render(<VoiceNotes />)
    act(() => transcriptCb?.({ text: 'Ship recipe-based pricing.', path: '/x/y.txt' }))
    expect(screen.getByText('Ship recipe-based pricing.')).toBeDefined()
    expect(screen.getByText(/Copied/i)).toBeDefined()
    expect(screen.getByText(/Latest transcript/i)).toBeDefined()
  })
})
