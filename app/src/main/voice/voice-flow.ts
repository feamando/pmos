/**
 * Voice Flow — global-hotkey voice transcription for HelloAI.
 *
 * UX:
 *   Alt+R  → start recording (green overlay appears)
 *   Alt+S  → stop recording → save → Whisper transcribe → Haiku → Brain → clipboard
 *
 * Architecture (no native deps):
 *   - globalShortcut registers Alt+R / Alt+S from anywhere on the OS.
 *   - A hidden recorder BrowserWindow does getUserMedia + MediaRecorder.
 *   - A frameless, transparent, click-through overlay window shows the green ●.
 *   - Audio is saved to <user>/brain/Audio/recordings/, transcribed by the bundled
 *     audio_transcriber.py (Whisper), then processed by voice_note_processor.py (Haiku).
 *   - Latest transcript is pushed to the main window and copied to the clipboard.
 *
 * Transcription/processing is local + Anthropic-only; no audio leaves the machine
 * except the transcript text sent to Claude Haiku via the existing Bedrock bridge.
 */

import { app, BrowserWindow, globalShortcut, clipboard, ipcMain, screen } from 'electron'
import path from 'path'
import { existsSync, mkdirSync, writeFileSync } from 'fs'
import { execFile } from 'child_process'
import { getInstallConfig } from '../installer/config-store'
import { logInfo, logError } from '../installer/logger'

let recorderWin: BrowserWindow | null = null
let overlayWin: BrowserWindow | null = null
let isRecording = false
let getMainWindow: () => BrowserWindow | null = () => null

const START_ACCEL = 'Alt+R'
const STOP_ACCEL = 'Alt+S'

// --- path resolution --------------------------------------------------------

function getPythonBin(pmosPath: string): string {
  const venvPython = path.join(pmosPath, '.venv', 'bin', 'python3')
  return existsSync(venvPython) ? venvPython : 'python3'
}

/** Resolve a media tool across bundle (app) and canonical (dev) layouts. */
function resolveMediaTool(pmosPath: string, file: string): string | null {
  const candidates = [
    // HelloAI app bundle (only when running packaged — resourcesPath set & absolute)
    process.resourcesPath
      ? path.join(process.resourcesPath, 'bundle', 'plugins', 'pm-os-base', 'tools', 'media', file)
      : null,
    // Canonical dev checkout
    path.join(pmosPath, 'v5', 'plugins', 'pm-os-base', 'tools', 'media', file),
    // Legacy common fallback
    path.join(pmosPath, 'common', 'tools', 'media', file),
  ]
  return candidates.find((c) => c && existsSync(c)) || null
}

function recordingsDir(pmosPath: string): string {
  const dir = path.join(pmosPath, 'user', 'brain', 'Audio', 'recordings')
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true })
  return dir
}

// --- overlay (green ● indicator) -------------------------------------------

function createOverlay(): void {
  if (overlayWin && !overlayWin.isDestroyed()) return
  const display = screen.getPrimaryDisplay()
  const { width } = display.workAreaSize
  overlayWin = new BrowserWindow({
    width: 120,
    height: 44,
    x: width - 140,
    y: 24,
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    focusable: false,
    show: false,
    webPreferences: { contextIsolation: true },
  })
  overlayWin.setIgnoreMouseEvents(true) // click-through
  overlayWin.setAlwaysOnTop(true, 'screen-saver')
  const html =
    'data:text/html,' +
    encodeURIComponent(
      `<html><body style="margin:0;background:transparent;overflow:hidden;font-family:-apple-system,sans-serif">
        <div style="display:flex;align-items:center;gap:8px;background:rgba(20,20,20,.82);
          border-radius:22px;padding:8px 14px;height:28px;color:#fff;font-size:13px">
          <span style="width:12px;height:12px;border-radius:50%;background:#27c93f;
            box-shadow:0 0 8px #27c93f;animation:p 1.2s ease-in-out infinite"></span>
          <span>Recording</span>
        </div>
        <style>@keyframes p{0%,100%{opacity:1}50%{opacity:.35}}</style>
      </body></html>`
    )
  overlayWin.loadURL(html)
}

function showOverlay(): void {
  createOverlay()
  overlayWin?.showInactive()
}

function hideOverlay(): void {
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide()
}

// --- hidden recorder window -------------------------------------------------

function createRecorder(): void {
  if (recorderWin && !recorderWin.isDestroyed()) return
  recorderWin = new BrowserWindow({
    width: 1,
    height: 1,
    show: false,
    webPreferences: {
      contextIsolation: false,
      nodeIntegration: true, // recorder needs ipcRenderer + getUserMedia
    },
  })
  // Load recorder.html from the renderer origin (http://localhost in dev,
  // file:// in prod). A data: URL is NOT a secure context, so getUserMedia /
  // navigator.mediaDevices would be undefined there.
  if (process.env.ELECTRON_RENDERER_URL) {
    recorderWin.loadURL(`${process.env.ELECTRON_RENDERER_URL}/recorder.html`)
  } else {
    recorderWin.loadFile(path.join(__dirname, '../renderer/recorder.html'))
  }
}

// --- the flow ---------------------------------------------------------------

function notify(channel: string, payload: unknown): void {
  const win = getMainWindow()
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload)
}

function startRecording(): void {
  if (isRecording) return
  const config = getInstallConfig()
  if (!config.pmosPath) {
    logError('voice', 'No pmosPath configured; cannot record')
    return
  }
  createRecorder()
  isRecording = true
  showOverlay()
  notify('voice-state', { recording: true })
  // Send rec-start only once the recorder page is loaded (loadURL/loadFile is async).
  const wc = recorderWin?.webContents
  if (wc) {
    if (wc.isLoading()) {
      wc.once('did-finish-load', () => wc.send('rec-start'))
    } else {
      wc.send('rec-start')
    }
  }
  logInfo('voice', 'Recording started')
}

function stopRecording(): void {
  if (!isRecording) return
  isRecording = false
  hideOverlay()
  notify('voice-state', { recording: false, processing: true })
  recorderWin?.webContents.send('rec-stop')
  logInfo('voice', 'Recording stopped; awaiting audio')
}

function transcribeAndProcess(pmosPath: string, audioPath: string): void {
  const transcriber = resolveMediaTool(pmosPath, 'audio_transcriber.py')
  const processor = resolveMediaTool(pmosPath, 'voice_note_processor.py')
  if (!transcriber) {
    notify('voice-state', { recording: false, processing: false, error: 'transcriber not found' })
    return
  }
  const py = getPythonBin(pmosPath)
  const env = { ...process.env, PM_OS_ROOT: pmosPath, PM_OS_USER: path.join(pmosPath, 'user') }

  execFile(py, [transcriber, '--file', audioPath, '--json', '--quiet'],
    { timeout: 600000, env },
    (err, stdout) => {
      if (err) {
        logError('voice', `Transcription failed: ${err.message}`)
        notify('voice-state', { recording: false, processing: false, error: 'transcription failed' })
        return
      }
      let txtPath = ''
      let transcript = ''
      try {
        const res = JSON.parse(stdout.trim())
        txtPath = res.txt_path || ''
        if (txtPath && existsSync(txtPath)) {
          // eslint-disable-next-line @typescript-eslint/no-var-requires
          transcript = require('fs').readFileSync(txtPath, 'utf-8')
        }
      } catch { /* keep raw */ }

      // Clipboard + UI immediately (step 6 + 7) — don't wait on Haiku.
      if (transcript) {
        clipboard.writeText(transcript.trim())
        notify('voice-transcript', { text: transcript.trim(), path: txtPath })
      }
      notify('voice-state', { recording: false, processing: false })

      // Step 5: Haiku → Brain, fire-and-forget (best-effort).
      if (processor && txtPath) {
        execFile(py, [processor, '--transcript', txtPath, '--quiet'],
          { timeout: 120000, env },
          (perr) => { if (perr) logError('voice', `Haiku processing failed: ${perr.message}`) })
      }
    })
}

// --- public init ------------------------------------------------------------

export function initVoiceFlow(mainWindowGetter: () => BrowserWindow | null): void {
  getMainWindow = mainWindowGetter

  // Receive audio from the recorder window, save it, kick off the pipeline.
  ipcMain.on('rec-data', (_e, base64: string) => {
    const config = getInstallConfig()
    if (!config.pmosPath) return
    const dir = recordingsDir(config.pmosPath)
    const stamp = new Date().toISOString().replace(/[:.]/g, '-')
    const file = path.join(dir, `${stamp}.webm`)
    try {
      writeFileSync(file, Buffer.from(base64, 'base64'))
      logInfo('voice', `Saved recording: ${file}`)
      transcribeAndProcess(config.pmosPath, file)
    } catch (err) {
      logError('voice', `Failed to save recording: ${(err as Error).message}`)
      notify('voice-state', { recording: false, processing: false, error: 'save failed' })
    }
  })
  ipcMain.on('rec-error', (_e, msg: string) => {
    logError('voice', `Recorder error: ${msg}`)
    isRecording = false
    hideOverlay()
    notify('voice-state', { recording: false, processing: false, error: 'mic error' })
  })
  ipcMain.on('rec-started', () => logInfo('voice', 'Recorder confirmed start'))

  // Global hotkeys (Alt = Option on macOS).
  const okStart = globalShortcut.register(START_ACCEL, startRecording)
  const okStop = globalShortcut.register(STOP_ACCEL, stopRecording)
  if (!okStart || !okStop) {
    logError('voice', `Failed to register hotkeys (start=${okStart} stop=${okStop})`)
  } else {
    logInfo('voice', `Voice hotkeys registered: ${START_ACCEL} / ${STOP_ACCEL}`)
  }

  app.on('will-quit', () => {
    globalShortcut.unregister(START_ACCEL)
    globalShortcut.unregister(STOP_ACCEL)
  })
}

// Exposed for tests.
export const _internals = { resolveMediaTool, getPythonBin, START_ACCEL, STOP_ACCEL }
