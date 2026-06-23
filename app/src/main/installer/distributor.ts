import * as fs from 'fs'
import * as path from 'path'
import * as crypto from 'crypto'
import { logInfo, logError, logOk } from './logger'
import type { StepResult } from './dep-installer'

function copyRecursive(src: string, dest: string, onFile?: (rel: string) => void, baseDir?: string): number {
  let count = 0
  const base = baseDir || src

  fs.mkdirSync(dest, { recursive: true })

  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name)
    const destPath = path.join(dest, entry.name)

    if (entry.isDirectory()) {
      count += copyRecursive(srcPath, destPath, onFile, base)
    } else {
      // Skip if destination is newer
      if (fs.existsSync(destPath)) {
        const srcStat = fs.statSync(srcPath)
        const destStat = fs.statSync(destPath)
        if (destStat.mtimeMs > srcStat.mtimeMs) {
          continue
        }
      }

      fs.copyFileSync(srcPath, destPath)

      // Set executable on Python scripts
      if (entry.name.endsWith('.py') || entry.name.endsWith('.sh')) {
        try { fs.chmodSync(destPath, 0o755) } catch { /* ignore */ }
      }

      const rel = path.relative(base, srcPath)
      onFile?.(rel)
      count++
    }
  }

  return count
}

function checksumFile(filePath: string): string {
  const content = fs.readFileSync(filePath)
  return crypto.createHash('sha256').update(content).digest('hex')
}

export async function distributePmos(
  bundlePath: string,
  targetPath: string,
  onProgress?: (copied: number, total: number) => void,
): Promise<StepResult> {
  const start = Date.now()
  const bundleCommon = path.join(bundlePath, 'common')
  const targetCommon = path.join(targetPath, 'common')

  try {
    let fileCount = 0
    let verifyOk = true

    // Legacy common/ distribution is OPTIONAL. The public/plugin-based bundle
    // ships no common/ — tools/commands/pipelines live inside each plugin
    // (bundle/plugins/ -> v5/plugins/). Only copy common/ if the bundle has it
    // (older monorepo bundles); otherwise skip without failing the install.
    if (fs.existsSync(bundleCommon)) {
      logInfo('installer', `Distributing common/ from ${bundleCommon} to ${targetCommon}`)
      let totalFiles = 0
      const countDir = (dir: string) => {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
          if (entry.isDirectory()) countDir(path.join(dir, entry.name))
          else totalFiles++
        }
      }
      countDir(bundleCommon)

      let copied = 0
      fileCount = copyRecursive(bundleCommon, targetCommon, (rel) => {
        copied++
        onProgress?.(copied, totalFiles)
      })

      // Verify manifest checksums (sample 10%)
      const manifestPath = path.join(bundleCommon, 'MANIFEST.json')
      if (fs.existsSync(manifestPath)) {
        try {
          const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'))
          const entries = Object.entries(manifest) as [string, string][]
          const sampleSize = Math.max(1, Math.ceil(entries.length * 0.1))
          const sample = entries.sort(() => Math.random() - 0.5).slice(0, sampleSize)

          for (const [file, expectedHash] of sample) {
            const targetFile = path.join(targetCommon, file)
            if (fs.existsSync(targetFile)) {
              const actualHash = checksumFile(targetFile)
              if (actualHash !== expectedHash) {
                logError('installer', `Checksum mismatch: ${file}`)
                verifyOk = false
              }
            }
          }
        } catch {
          logInfo('installer', 'Manifest verification skipped (parse error)')
        }
      }
    } else {
      logInfo('installer', 'No bundle/common (plugin-based bundle) — skipping legacy common/ distribution')
    }

    // Distribute plugins (bundle/plugins/ -> target/v5/plugins/)
    const bundlePlugins = path.join(bundlePath, 'plugins')
    let pluginFileCount = 0
    if (fs.existsSync(bundlePlugins)) {
      const targetPlugins = path.join(targetPath, 'v5', 'plugins')
      logInfo('installer', `Distributing plugins from ${bundlePlugins} to ${targetPlugins}`)
      pluginFileCount = copyRecursive(bundlePlugins, targetPlugins)
      logOk('installer', `Distributed ${pluginFileCount} plugin files`)
    }

    // Distribute templates (bundle/templates/ -> target/v5/templates/)
    const bundleTemplates = path.join(bundlePath, 'templates')
    if (fs.existsSync(bundleTemplates)) {
      const targetTemplates = path.join(targetPath, 'v5', 'templates')
      copyRecursive(bundleTemplates, targetTemplates)
    }

    const duration = (Date.now() - start) / 1000
    const allFiles = fileCount + pluginFileCount
    logOk('installer', `Distributed ${allFiles} files (${duration.toFixed(1)}s)`)
    return {
      success: true,
      message: `${allFiles} files distributed${verifyOk ? '' : ' (checksum warnings)'}`,
      duration,
    }
  } catch (err: any) {
    logError('installer', `Distribution failed: ${err.message}`)
    return { success: false, message: err.message, duration: (Date.now() - start) / 1000 }
  }
}
