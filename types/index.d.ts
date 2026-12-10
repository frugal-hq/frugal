export type NoticeRow = {
  id: string
  kind: string
  provider: string
  name: string
  dismissed: null
}

declare module 'claude-code' {
  interface PluginState {
    frugal: { rows: NoticeRow[]; language: 'en' | 'es' }
  }
}
