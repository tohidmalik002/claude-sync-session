import type { Register } from 'claude-code'

// session-sync: every command and sync is answered by these hooks and the
// Python core alone, so no model call and no tokens. Only a synced session gets a
// short rules reminder for Claude when it opens.

type Waiting = { id: string; title: string; project: string; writer: string; here: boolean }
type Opened = { rules?: string; warning?: string | null }

// Runs the Python core with the current session's history path appended.
async function core($: any, args: string[]): Promise<string> {
  const env = await $.process.hookEnv()
  const { transcriptPath } = await $.session.info()
  const script = `${env.CLAUDE_PLUGIN_ROOT}/core/claude_sync.py`
  const tail = transcriptPath ? ['--transcript', transcriptPath] : []
  let failure = ''
  for (const python of ['python', 'py']) {
    try {
      const r = await $.process.run([python, script, ...args, ...tail], {
        timeoutMs: 600_000,
        env: { ...env, PYTHONIOENCODING: 'utf-8' },
      })
      if (r.exitCode !== 0 && r.stderr) return `session-sync failed:\n${r.stderr.trimEnd()}`
      return (r.stdout || r.stderr || '').trimEnd()
    } catch (err) {
      failure = `session-sync couldn't start Python (${python}): ${String(err)}`
    }
  }
  return failure
}

// The core asks for a session rename with a line "@@title<TAB>local_id<TAB>new title".
// It's done through the app's own rename tool, called directly: no tokens.
async function applyRenames($: any, text: string): Promise<string> {
  const keep: string[] = []
  for (const line of text.split('\n')) {
    if (!line.startsWith('@@title\t')) {
      keep.push(line)
      continue
    }
    const [, id, title] = line.split('\t')
    try {
      const r = await $.mcp.call('ccd_session_mgmt', 'set_session_title', { session_id: id, title })
      if (r?.isError) keep.push(`(Couldn't change the title to "${title}"; you can rename it yourself.)`)
    } catch {
      keep.push(`(Couldn't change the title to "${title}"; you can rename it yourself.)`)
    }
  }
  return keep.join('\n')
}

// Offer the restart that shows new messages or loads an update. Always asks.
async function offerRestart($: any, why: string, then = 'Restart Claude now to see them?'): Promise<void> {
  try {
    const pick = await $.ui.ask(`${why} ${then}`, {
      options: ['Restart now', 'Later'],
      header: 'Restart',
    })
    if (pick === 'Restart now') await core($, ['restart'])
  } catch {
    // dismissed: nothing to do
  }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'sync-session',
      description: 'Keep this session in sync across your devices (no tokens used)',
    })
    const started = await next(e)
    // In the background: sync this session if it's synced, then brief Claude.
    void (async () => {
      const raw = await core($, ['opened'])
      if (!raw.startsWith('{')) return
      let opened: Opened
      try {
        opened = JSON.parse(raw)
      } catch {
        return
      }
      if (opened.rules) {
        await $.session.append({ message: { type: 'user', content: [{ type: 'text', text: opened.rules }] } })
      }
      if (opened.warning) {
        $.ui.toast(opened.warning, { timeoutMs: 20_000 })
        await offerRestart($, 'This session has newer messages from your other PC.')
      }
    })()
    return started
  })

  // After each reply: upload this session if it's synced (and fetch anything newer).
  on('turn.complete', async ($, e, next) => {
    const result = await next(e)
    void (async () => {
      const said = (await applyRenames($, await core($, ['sync-this', '--quiet']))).trim()
      if (!said) return
      $.ui.toast(`🔃 ${said}`, { timeoutMs: 8_000 })
      // Match the core's own status phrases only, never a session title that happens to say "fork".
      if (/ {2}(new messages arrived|both PCs added messages)/.test(said))
        await offerRestart($, 'New messages arrived from your other PC.')
    })()
    return result
  })

  on('command.run', { command: 'sync-session' }, async ($, e) => {
    const args = (e.args ?? '').trim().split(/\s+/).filter(Boolean)
    const done = (text: string) => ({ text: text || 'session-sync: no output.', isTextDisplayOnly: true as const })

    // "/sync-session continue" with no ID: offer a pick list in the app's own dialog.
    if (args.length === 1 && args[0]?.toLowerCase() === 'continue') {
      const raw = await core($, ['continue', '--json'])
      let waiting: Waiting[]
      try {
        waiting = JSON.parse(raw)
      } catch {
        return done(raw)
      }
      const here = waiting.filter(w => w.here)
      if (here.length === 0) return done(await core($, ['continue']))
      const label = (w: Waiting) => `${w.title.slice(0, 50)} · ${w.writer}`
      const shown = here.slice(0, here.length > 4 ? 3 : 4)
      const options = shown.map(label)
      if (here.length > 4) options.push('Show all')
      let picked: string
      try {
        picked = await $.ui.ask('Which synced session should continue here?', { options, header: 'Continue' })
      } catch {
        return done('No session picked.')
      }
      const chosen = shown.find(w => label(w) === picked)
      if (!chosen) return done(await core($, ['continue']))
      const result = await core($, ['continue', chosen.id])
      if (/ is ready (on this PC|in this profile) \(/.test(result)) void offerRestart($, 'The session is ready.')
      return done(result)
    }

    const out = await applyRenames($, await core($, args))
    if (args[0]?.toLowerCase() === 'update' && out.includes('session-sync updated from'))
      void offerRestart($, 'session-sync was updated.', 'Restart Claude now to load the new version?')
    return done(out)
  })
}
