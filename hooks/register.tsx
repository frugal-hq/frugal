import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { NoticeRow } from '../types'

const rows = atom({ plugin: 'frugal', key: 'rows' } as const, [])
const language = atom({ plugin: 'frugal', key: 'language' } as const, 'en')

type Band = { active: boolean; refreshId: number }

function promptLanguage(text: string): 'en' | 'es' {
  const handoff = /^Language:[ \t]*([a-z]{2})[ \t]*\r?$/im.exec(text)?.[1]
  if (handoff) return handoff.toLowerCase() === 'es' ? 'es' : 'en'
  const words = text.match(/\b(?:que|de|la|el|por|para|con|es|una|pero|como|esto|hay)\b/gi)
  return /[¿¡ñáéíóúü]/i.test(text) || (words?.length ?? 0) >= 2 ? 'es' : 'en'
}

function notice($: EngineInterface, env: Record<string, string>, args: string[]) {
  return $.process.run(['python', `${$.plugin.root}/accounts/server.py`, 'notice', ...args], { env })
}

async function refresh($: EngineInterface, band: Band) {
  if (!band.active) return
  const id = ++band.refreshId
  try {
    const { exitCode, stdout } = await notice($, await $.process.hookEnv(), ['band', '--json'])
    if (exitCode !== 0) return
    const result: NoticeRow[] = stdout.trim() ? JSON.parse(stdout) : []
    if (Array.isArray(result)) {
      await update($, rows, previous => id === band.refreshId ? result : previous)
    }
  } catch {
    // Keep the last rows if the notice command fails.
  }
}

async function act($: EngineInterface, band: Band, action: () => Promise<unknown>) {
  try {
    await action()
  } catch {
    // Refresh even when the action fails.
  }
  await refresh($, band)
}

async function dismiss($: EngineInterface, id: string, all: boolean) {
  const env = await $.process.hookEnv()
  const sid = env.CLAUDE_CODE_SESSION_ID
  if (all) {
    await notice($, env, ['dismiss', id, '--all'])
  } else if (sid) {
    await notice($, env, ['dismiss', id, '--session', sid])
  }
}

export const register: Register = on => {
  const band: Band = { active: false, refreshId: 0 }

  on('session.start', async ($, e, next) => {
    try {
      if (await $.env.get('FRUGAL_DELEGATED') === undefined &&
          await $.env.get('FRUGAL_NO_ACCOUNTS') === undefined &&
          await $.env.get('FRUGAL_DECK') === undefined) {
        const { deny } = await $.env.set('FRUGAL_BAND', '1')
        band.active = !deny
        await refresh($, band)
      }
    } catch {
      // Leave the command hook's fallback available if setup fails.
    }
    return next(e)
  })

  on('prompt.submit', async ($, e, next) => {
    try {
      if (band.active && !e.isMeta &&
          ['composer', 'bridge', 'sdk', 'channel', 'slack-ping', 'unclassified'].includes(e.origin.kind)) {
        await update($, language, () => promptLanguage(e.text))
      }
    } catch {
      // Keep the last language if state is unavailable.
    }
    const result = await next(e)
    await refresh($, band)
    return result
  }).catch(($, e, next) => next(e))

  on('turn.complete', async ($, e, next) => {
    await refresh($, band)
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (!e.props.hasSurvey) {
      try {
        const accounts = await read($, rows)
        const first = accounts[0]
        if (band.active && first) {
          const spanish = await read($, language) === 'es'
          const { Box, Text, Button } = $.ui.resolve(e)
          const id = first.id
          const more = accounts.length - 1

          return (
            <Box flexDirection="column">
              {accounts.map((account, index) => (
                <Box key={account.id} flexDirection="column">
                  <Box flexDirection="row" flexWrap="wrap" gap={1}>
                    <Text color="warning">⚠ frugal: <Text bold>{account.name}</Text> {spanish ? 'necesita iniciar sesión' : 'needs to sign in'}</Text>
                    {index === 0 && more > 0 && <Text>(+{more} {spanish ? 'más' : 'more'})</Text>}
                  </Box>
                  {index === 0 && <Box flexDirection="row" flexWrap="wrap" gap={2} paddingLeft={2}>
                    <Button key="login" hotkey="1" plain
                      label={spanish ? 'Iniciar sesión' : 'Sign in'}
                      onPress={() => act($, band, () => $.prompt.submit({ text: `/frugal:accounts login ${id}` }))}
                    />
                    <Button key="hide-chat" hotkey="2" plain
                      label={spanish ? 'Ocultar en este chat' : 'Hide in this chat'}
                      onPress={() => act($, band, () => dismiss($, id, false))}
                    />
                    <Button key="hide-all" hotkey="3" plain
                      label={spanish ? 'Ocultar en todos' : 'Hide everywhere'}
                      onPress={() => act($, band, () => dismiss($, id, true))}
                    />
                  </Box>}
                </Box>
              ))}
            </Box>
          )
        }
      } catch {
        // Yield the band if state or UI is unavailable.
      }
    }
    return next(e)
  })
}
