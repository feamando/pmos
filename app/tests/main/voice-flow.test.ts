import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import fs from 'fs'
import path from 'path'
import os from 'os'

// electron is not available in the node test env — stub the surface voice-flow imports.
vi.mock('electron', () => ({
  app: { on: vi.fn() },
  BrowserWindow: class {},
  globalShortcut: { register: vi.fn(() => true), unregister: vi.fn() },
  clipboard: { writeText: vi.fn() },
  ipcMain: { on: vi.fn() },
  screen: { getPrimaryDisplay: () => ({ workAreaSize: { width: 1440, height: 900 } }) },
}))
vi.mock('../../src/main/installer/config-store', () => ({ getInstallConfig: vi.fn() }))
vi.mock('../../src/main/installer/logger', () => ({ logInfo: vi.fn(), logError: vi.fn() }))

import { _internals } from '../../src/main/voice/voice-flow'

let tmp: string

beforeEach(() => {
  tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'voice-test-'))
})
afterEach(() => {
  fs.rmSync(tmp, { recursive: true, force: true })
})

describe('voice-flow hotkeys', () => {
  it('uses Alt+R / Alt+S (Option on macOS)', () => {
    expect(_internals.START_ACCEL).toBe('Alt+R')
    expect(_internals.STOP_ACCEL).toBe('Alt+S')
  })
})

describe('getPythonBin', () => {
  it('prefers the venv python when present', () => {
    const venvBin = path.join(tmp, '.venv', 'bin')
    fs.mkdirSync(venvBin, { recursive: true })
    fs.writeFileSync(path.join(venvBin, 'python3'), '#!/bin/sh\n')
    expect(_internals.getPythonBin(tmp)).toBe(path.join(tmp, '.venv', 'bin', 'python3'))
  })

  it('falls back to python3 when no venv', () => {
    expect(_internals.getPythonBin(tmp)).toBe('python3')
  })
})

describe('resolveMediaTool', () => {
  it('finds the tool in the canonical v5 layout', () => {
    const dir = path.join(tmp, 'v5', 'plugins', 'pm-os-base', 'tools', 'media')
    fs.mkdirSync(dir, { recursive: true })
    fs.writeFileSync(path.join(dir, 'audio_transcriber.py'), '# tool')
    const resolved = _internals.resolveMediaTool(tmp, 'audio_transcriber.py')
    expect(resolved).toBe(path.join(dir, 'audio_transcriber.py'))
  })

  it('returns null when the tool is absent everywhere', () => {
    expect(_internals.resolveMediaTool(tmp, 'nonexistent.py')).toBeNull()
  })
})
