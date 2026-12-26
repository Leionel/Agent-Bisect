const strokes={
  map:'m3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16m6-14v16',
  agent:'M12 2v4m-2-4h4M5 7h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H9l-4 3v-3a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2ZM9 12v2m6-2v2M1 11v4m22-4v4',
  box:'M3 7 12 2l9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M7 4.8l9 5',
  ticket:'M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4ZM15 5v3m0 3v2m0 3v3',
  chart:'M4 20h17M5 16v-4m6 4V4m6 12V8',
  down:'m6 9 6 6 6-6',right:'m9 6 6 6-6 6',menu:'M3 6h18M3 12h18M3 18h18',
  history:'M8 6h13M8 12h13M8 18h13M3 6h.5M3 12h.5M3 18h.5',
  branch:'M6 3v11M18 9a9 9 0 0 1-9 9M9 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0M21 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  flask:'M9 3h6m-5 0v7L3 20q0 1 2 1h14q2 0 2-1l-7-10V3M7 15h10',
  file:'M5 2h9l5 5v15H5zM14 2v6h5M8 12h8m-8 4h6',layers:'m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  download:'M3 16v5h18v-5M12 3v12m-5-5 5 5 5-5',play:'M6 4v16l13-8z',pause:'M8 5v14M16 5v14',
  check:'M4 12l5 5L20 6',close:'M5 5l14 14M19 5 5 19',minus:'M5 12h14',plus:'M5 12h14M12 5v14',
  compare:'M3 4h18v16H3zM12 4v16',swap:'M3 7h17l-4-4m5 14H4l4 4',
  log:'M2 12h5l3-8 4 16 3-8h5',arrow:'M3 12h18l-6-6m6 6-6 6',
  refresh:'M21 12a9 9 0 1 1-2.64-6.36L21 8M21 3v5h-5',
  settings:'M3 7h4m5 0h9M3 17h10m5 0h3M12 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  shield:'M12 2q4 3 8 3v7q0 6-8 10-8-4-8-10V5q4 0 8-3m-4 9 3 3 5-5',
  mail:'M2 5h20v14H2zM2 5l10 8L22 5',clip:'M8 5H4v16h16V5h-4M9 3h6v4H9zM8 12h8m-8 4h6',
  back:'M18 5v14L7 12zM4 5v14',next:'M6 5v14l11-7zM20 5v14',copy:'M9 9h12v12H9zM15 6V3H3v12h3',
  search:'M17 17l5 5M19 11a8 8 0 1 1-16 0 8 8 0 1 1 16 0'
}
export const ic=(key,size=19)=>`<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="${strokes[key]}"/></svg>`
export const logo=`<svg width="34" height="34" viewBox="110 180 1034 900" fill="none" aria-hidden="true"><path class="ab-logo-body" fill="currentColor" d="M139 1050 529 217H725L794.3 365 672 506 627 410 532 613H579L200 1050Z"/><path class="ab-logo-body" fill="currentColor" d="M271 1050 823.3 427 1115 1050H814L760 931H488L435 1050Z"/><path class="ab-logo-fork" fill="#2B70FF" d="M496.2 796 823.3 427 880 548 785 681 1025 1050H868L713 796Z"/></svg>`
export const cube=`<svg viewBox="0 0 80 86" width="76" aria-hidden="true"><defs><linearGradient id="top"><stop stop-color="#9dc6ff"/><stop offset="1" stop-color="#4282ff"/></linearGradient><linearGradient id="edge" x2="0" y2="1"><stop stop-color="#478eff"/><stop offset="1" stop-color="#0543ed"/></linearGradient></defs><path fill="url(#top)" d="M4 23 40 3l36 20-36 20Z"/><path fill="url(#edge)" d="M4 23 40 43v40L4 63Z"/><path fill="#1356f6" d="M76 23 40 43v40l36-20Z"/><path fill="#fff" opacity=".6" d="M18 31 54 11l8 4-36 20v15l-8-4Z"/><path fill="#eff7ff" opacity=".4" d="M18 15 54 35l8-4L26 11Z"/><path stroke="#b6d7ff" fill="none" d="m49 62 18-10v6L49 68Z"/></svg>`
export const zip=`<svg width="51" viewBox="0 0 50 60" aria-label="ZIP"><path d="M6 2h24l14 14v40H6zM30 2v14h14" fill="white" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round"/><path stroke="currentColor" stroke-width="5" stroke-dasharray="2 2" d="M20 3v19"/><path fill="currentColor" d="M4 32h42v21q0 5-5 5H9q-5 0-5-5zM16 22h8v7h-8z"/><rect x="4" y="32" width="42" height="26" rx="3" fill="currentColor"/><text fill="white" x="25" y="50" font-size="16" font-family="Arial" text-anchor="middle" font-weight="bold">ZIP</text></svg>`
