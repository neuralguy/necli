import { useEffect, useLayoutEffect, useRef } from 'react'
import { Channel, invoke } from '@tauri-apps/api/core'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { useTr } from './locale.ts'

export default function Shell(
  { ready, done, fail, visible, theme }: {
    ready: () => void
    done: () => void
    fail: (e: unknown) => void
    visible: boolean
    theme: string
  },
) {
  const tr = useTr()
  const language = useRef(tr)
  useLayoutEffect(() => {
    language.current = tr
  }, [tr])
  const host = useRef<HTMLDivElement>(null)
  const consoleRef = useRef<Terminal | null>(null)
  useLayoutEffect(() => {
    const el = host.current!
    const term = new Terminal({
      fontSize: 13,
      fontFamily: '"DejaVu Sans Mono", monospace',
      scrollback: 10000,
    })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(el)
    consoleRef.current = term
    ready()
    let id = '', alive = true, exited = false
    const output = new Channel<{ data: number[] } | { exit: number | null }>()
    output.onmessage = (event) => {
      if (!alive) return
      if ('data' in event) term.write(Uint8Array.from(event.data))
      else {
        exited = true
        term.options.disableStdin = true
        term.writeln(
          `\r\n${language.current('Процесс завершён', 'Process exited')} · ${
            event.exit ?? language.current('нет кода', 'no exit code')
          }`,
        )
        done()
      }
    }
    const resize = () => {
      if (el.clientWidth > 0 && el.clientHeight > 0) fit.fit()
    }
    resize()
    const watcher = new ResizeObserver(resize)
    watcher.observe(el)
    const stop = () => {
      if (id && !exited) invoke('terminal', { id }).catch(fail)
    }
    let io = invoke<string>('open_terminal', { cols: term.cols, rows: term.rows, output }).then(
      (key) => {
        id = key
        if (!alive) stop()
      },
    ).catch((e) => {
      exited = true
      if (alive) {
        term.options.disableStdin = true
        term.writeln(String(e))
        done()
      }
    })
    const send = (args: object) => {
      io = io.then(async () => {
        if (alive && !exited) await invoke('terminal', { id, ...args })
      }).catch(fail)
    }
    term.onResize(({ cols, rows }) => send({ dimensions: [cols, rows] }))
    term.onData((input) => send({ input }))
    return () => {
      alive = false
      stop()
      watcher.disconnect()
      term.dispose()
      consoleRef.current = null
    }
  }, [])
  useEffect(() => {
    const term = consoleRef.current
    if (!term) return
    const colors = getComputedStyle(host.current!)
    term.options.theme = {
      background: colors.backgroundColor,
      foreground: colors.color,
      cursor: colors.getPropertyValue('--mint').trim(),
      selectionBackground: colors.getPropertyValue('--tint').trim(),
    }
  }, [theme])
  return <div className='shell' ref={host} hidden={!visible} />
}
