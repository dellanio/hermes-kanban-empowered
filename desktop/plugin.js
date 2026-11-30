/**
 * kanban-empowered — the Desktop half of the plugin: the "Empowered" dashboard.
 *
 * Plain ESM loaded uncompiled by Hermes Desktop (no JSX: jsx()/jsxs() calls). It imports only
 * '@hermes/plugin-sdk', 'react' and 'react/jsx-runtime', and talks only to the plugin's own backend
 * (dashboard/plugin_api.py, mounted at /api/plugins/kanban-empowered) through ctx.rest:
 *
 *   GET  /settings  the two Desktop switches (sidebar entry, Kanban header button), the language and the version
 *   GET  /i18n      every ui.* string in the plugin language (the brand name is never translated)
 *   GET  /overview  metrics, "needs you", running cards, coordinator timeline, infrastructure (polled)
 *   GET  /count     the number of waits that need you (the Kanban header button's badge)
 *   GET  /item      one item: the reminder text exactly as Telegram shows it, conditions, comments
 *   GET  /graph     the project map of one board: up to 100 cards, links, levels and timeline periods
 *   GET  /upcoming  the next cards of one board, in Hermes' dispatch order (a forecast)
 *   GET  /card      one card for the map's read-only panel
 *   POST /answer    the owner's answer, classified and applied exactly like a Telegram reply
 *   POST /board-status  a board's status (active / suspended / done) from the "Projects" panel
 *   POST /outside   "run outside a worker" for one card (an answer then hands it off instead of unblocking)
 *
 * Board status: items of a suspended or done board come in overview.suspended and are shown in a collapsed
 * "Suspended projects (N)" section below "Needs you" (still openable and answerable); every item, running row
 * and the drawer carry a status tag (none for an active board). The "Projects" button opens a panel listing
 * each board with a status selector and a one-line note that new cards will not be started.
 *
 * Contributions: a full page at /kanban-empowered, a palette command, a sidebar row (only while the
 * show_sidebar_menu setting is on) and a compact "Empowered" button in the Kanban page header (only
 * while the hash route is /kanban, show_kanban_button is on and this Desktop exports
 * WORKSPACE_PAGE_HEADER_AREA; feature-detected through the namespace import). The button is registered
 * with `when: <route is /kanban>`; because Desktop's router navigates with pushState (no hashchange),
 * a route watcher (hashchange + popstate + a 500 ms ctx.setInterval string compare) re-registers it
 * when the route flips, so the area is rebuilt and the button never lingers on another page. Without
 * the bundled Kanban Desktop plugin the button is inert and the sidebar row still works.
 *
 * Styling uses the app's theme variables only (no hardcoded colours): amber (--ui-yellow) = needs you,
 * red (--ui-red) = incident, green (--ui-green) = running, violet (--ui-purple) = coordinator.
 */

import * as sdk from '@hermes/plugin-sdk'
import {
  Button,
  Codicon,
  ErrorState,
  host,
  PALETTE_AREA,
  ROUTES_AREA,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  SIDEBAR_NAV_AREA,
  Textarea,
  useQuery,
  useQueryClient
} from '@hermes/plugin-sdk'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Fragment, jsx, jsxs } from 'react/jsx-runtime'

const ID = 'kanban-empowered'
const BRAND = 'Kanban Empowered' // product name: never translated
const NAV_LABEL = 'Kanban-Empowered'
const BUTTON_LABEL = 'Empowered'
const ROUTE = '/kanban-empowered'
const KANBAN_ROUTE = '/kanban'
const SETTINGS_ROUTE = '/settings?tab=plugins&agent=' + ID
const POLL_MS = 10000
const SETTINGS_POLL_MS = 30000
const CLOCK_MS = 5000
const ROUTE_POLL_MS = 500

// English text used until GET /i18n answers, and when the backend cannot be reached at all.
const FALLBACK = {
  'ui.subtitle': 'Flow coordinator',
  'ui.filter.all': 'All boards',
  'ui.live': 'Live',
  'ui.offline': 'Offline',
  'ui.loading': 'Loading…',
  'ui.settings': 'Plugin settings',
  'ui.version': 'Installed plugin version',
  'ui.error.title': 'Kanban Empowered is not answering',
  'ui.error.backend': 'Enable the kanban-empowered plugin (plugins.enabled in config.yaml) and restart the gateway.',
  'ui.error.retry': 'Retry',
  'ui.age.s': '{n} s',
  'ui.age.min': '{n} min',
  'ui.age.h': '{n} h',
  'ui.age.d': '{n} d'
}

// Module state: bound in register(), reset on dispose (ES modules are never unloaded).
let pluginCtx = null

function api(path, opts) {
  if (!pluginCtx) {
    return Promise.reject(new Error('kanban-empowered is not loaded'))
  }

  return pluginCtx.rest(path, opts)
}

function storageGet(key, fallback) {
  try {
    return pluginCtx ? pluginCtx.storage.get(key, fallback) : fallback
  } catch (e) {
    return fallback
  }
}

function storageSet(key, value) {
  try {
    if (pluginCtx) {
      pluginCtx.storage.set(key, value)
    }
  } catch (e) {
    // a full or blocked storage only loses the remembered filter
  }
}

// -- text ---------------------------------------------------------------------------------------
function fmt(text, vars) {
  return String(text).replace(/\{(\w+)\}/g, (whole, name) =>
    vars && vars[name] !== undefined && vars[name] !== null ? String(vars[name]) : whole
  )
}

function makeT(strings) {
  return (key, vars) => fmt(strings[key] ?? FALLBACK[key] ?? key, vars)
}

function ageText(t, seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0))

  if (s < 60) {
    return t('ui.age.s', { n: s })
  }

  if (s < 3600) {
    return t('ui.age.min', { n: Math.floor(s / 60) })
  }

  if (s < 86400) {
    return t('ui.age.h', { n: Math.floor(s / 3600) })
  }

  return t('ui.age.d', { n: Math.floor(s / 86400) })
}

function plural(t, key, n) {
  return t(n === 1 ? key + '.one' : key + '.many', { n })
}

function backendMissing(error) {
  return /\b404\b|not found/i.test(String((error && error.message) || error || ''))
}

// -- data ---------------------------------------------------------------------------------------
function useStrings() {
  const query = useQuery({
    queryKey: [ID, 'i18n'],
    queryFn: () => api('/i18n'),
    staleTime: 300000,
    retry: 1
  })

  return makeT((query.data && query.data.strings) || {})
}

function useVersion() {
  const query = useQuery({
    queryKey: [ID, 'settings'],
    queryFn: () => api('/settings'),
    staleTime: 300000,
    retry: 1
  })

  return (query.data && query.data.version) || ''
}

function overviewKey(board) {
  return [ID, 'overview', board || 'all']
}

function useOverview(board, interval) {
  return useQuery({
    queryKey: overviewKey(board),
    queryFn: () => api(board && board !== 'all' ? '/overview?board=' + encodeURIComponent(board) : '/overview'),
    refetchInterval: interval,
    staleTime: Math.floor(interval / 2), // two open windows share one fetch
    retry: 1
  })
}

function useClock() {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!pluginCtx) {
      return undefined
    }

    return pluginCtx.setInterval(() => setNow(Date.now()), CLOCK_MS)
  }, [])

  return now
}

// -- styles (scoped to .ke-root; theme variables only) -------------------------------------------
const CSS = `
.ke-root { container-type: inline-size; position: relative; height: 100%; overflow: hidden;
  color: var(--ui-text-primary); font-size: 0.8125rem; }
.ke-scroll { height: 100%; overflow: auto; }
.ke-wrap { display: flex; flex-direction: column; gap: 14px; padding: 16px 20px 28px; min-width: 0; }
.ke-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.ke-brand { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.ke-brand-name { font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; font-size: 0.875rem; }
.ke-brand-sub { color: var(--ui-text-tertiary); }
.ke-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.ke-live { display: inline-flex; align-items: center; gap: 6px; color: var(--ui-text-secondary); font-size: 0.75rem; }
.ke-dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex: none; }
.ke-dot-green { background: var(--ui-green); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ui-green) 22%, transparent); }
.ke-dot-red { background: var(--ui-red); }
.ke-dot-violet { background: var(--ui-purple); }
.ke-dot-amber { background: var(--ui-yellow); }
.ke-muted { color: var(--ui-text-tertiary); }
.ke-faint { color: var(--ui-text-quaternary); }
.ke-metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.ke-metric { border: 1px solid var(--ui-stroke-tertiary); border-radius: 8px; padding: 10px 12px;
  background: var(--ui-bg-quaternary); border-top: 2px solid var(--ke-tone, var(--ui-stroke-secondary)); }
.ke-metric-value { font-size: 1.5rem; font-weight: 650; line-height: 1.2; color: var(--ke-tone, var(--ui-text-primary)); }
.ke-metric-label { color: var(--ui-text-secondary); font-size: 0.75rem; }
.ke-cols { display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr); gap: 14px; align-items: start; }
.ke-card-actions { display: inline-flex; gap: 4px; flex: none; }
.ke-chain-summary { color: var(--ui-text-secondary); font-size: 0.75rem; line-height: 1.5; margin-bottom: 8px; }
.ke-chain-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 8px; }
.ke-chain-arrow { text-align: center; color: var(--ui-text-quaternary); line-height: 1; padding: 5px 0; }
.ke-chain-node { border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; padding: 7px 9px; min-width: 0;
  background: var(--ui-bg-quaternary); display: flex; flex-direction: column; gap: 3px; }
.ke-chain-root { border-color: var(--ui-yellow); border-left-width: 3px; }
.ke-chain-start { color: var(--ui-yellow); font-size: 0.6875rem; font-weight: 600; }
.ke-chain-name { font-weight: 600; font-size: 0.8125rem; overflow-wrap: anywhere; }
.ke-col { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.ke-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.ke-tab { padding: 7px 14px; border: 1px solid transparent; border-bottom: none; border-radius: 6px 6px 0 0; background: none;
  color: var(--ui-text-tertiary); cursor: pointer; font: inherit; }
.ke-tab[aria-selected="true"] { background: var(--ui-bg-quinary); border-color: var(--ui-stroke-tertiary); color: var(--ui-text-primary); font-weight: 600; }
.ke-flow-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; color: var(--ui-text-tertiary); }
.ke-chip-btn { border: 1px solid var(--ui-stroke-tertiary); border-radius: 999px; padding: 2px 10px; background: none; color: var(--ui-text-secondary);
  cursor: pointer; font: inherit; font-size: 0.75rem; }
.ke-chip-btn[aria-pressed="true"] { background: var(--ui-bg-quaternary); color: var(--ui-text-primary); border-color: var(--ui-stroke-secondary); }
.ke-audit { border-left: 3px solid var(--ui-yellow); border-radius: 6px; padding: 10px 12px; line-height: 1.55;
  background: color-mix(in srgb, var(--ui-yellow) 8%, transparent); }
.ke-audit-title { font-weight: 600; margin-right: 4px; }
.ke-flow-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }
.ke-flow-wide { grid-column: 1 / -1; }
.ke-hbar-row { display: grid; grid-template-columns: minmax(80px, 140px) minmax(0, 1fr) auto; gap: 8px; align-items: center; }
.ke-hbar { display: flex; height: 14px; border-radius: 3px; overflow: hidden; background: var(--ui-bg-quaternary); }
.ke-hbar > span { display: block; height: 100%; }
.ke-legend { display: flex; flex-wrap: wrap; gap: 10px; color: var(--ui-text-tertiary); font-size: 0.75rem; }
.ke-swatch { display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 4px; vertical-align: middle; }
.ke-kpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.ke-kpi-value { font-size: 1.35rem; font-weight: 650; }
.ke-cols-bars { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 6px; align-items: end; height: 110px; }
.ke-col-bar { display: flex; flex-direction: column; justify-content: flex-end; align-items: center; gap: 3px; height: 100%; font-size: 0.6875rem;
  color: var(--ui-text-tertiary); text-align: center; }
.ke-col-bar > span:first-child { color: var(--ui-text-secondary); }
.ke-col-fill { width: 70%; border-radius: 3px 3px 0 0; min-height: 2px; }
.ke-section { border: 1px solid var(--ui-stroke-tertiary); border-radius: 10px; background: var(--ui-bg-quinary); min-width: 0; }
.ke-section-head { display: flex; align-items: center; gap: 8px; padding: 10px 12px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.ke-section-title { font-weight: 600; }
.ke-count { min-width: 20px; padding: 0 6px; border-radius: 999px; font-size: 0.6875rem; line-height: 18px; text-align: center;
  background: color-mix(in srgb, var(--ke-tone, var(--ui-text-tertiary)) 18%, transparent); color: var(--ke-tone, var(--ui-text-secondary)); }
.ke-section-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 10px; }
.ke-empty { color: var(--ui-text-tertiary); padding: 6px 0; }
.ke-card { border: 1px solid color-mix(in srgb, var(--ke-tone) 35%, var(--ui-stroke-tertiary)); border-left: 3px solid var(--ke-tone);
  border-radius: 8px; padding: 10px 12px; background: color-mix(in srgb, var(--ke-tone) 6%, transparent);
  display: flex; flex-direction: column; gap: 6px; min-width: 0; user-select: text; -webkit-user-select: text; }
.ke-card-top { display: flex; justify-content: space-between; gap: 10px; align-items: baseline; }
.ke-card-title { font-weight: 600; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ke-chips { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.ke-chip { font-size: 0.6875rem; padding: 1px 7px; border-radius: 999px; border: 1px solid var(--ui-stroke-tertiary);
  color: var(--ui-text-secondary); white-space: nowrap; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
.ke-chip-tone { border-color: color-mix(in srgb, var(--ke-tone) 45%, transparent); color: var(--ke-tone);
  background: color-mix(in srgb, var(--ke-tone) 12%, transparent); }
.ke-need { color: var(--ui-text-primary); white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; -webkit-user-select: text; }
.ke-code { font-family: var(--ui-font-mono, monospace); font-size: 0.85em; padding: 0 4px; border-radius: 4px;
  background: var(--ui-bg-quaternary); border: 1px solid var(--ui-stroke-tertiary); user-select: all; -webkit-user-select: all; }
.ke-cmd { display: flex; align-items: flex-start; gap: 8px; margin: 4px 0; padding: 6px 8px; border-radius: 6px;
  border: 1px solid var(--ui-stroke-tertiary); background: var(--ui-bg-quinary); }
.ke-cmd code { flex: 1; min-width: 0; font-family: var(--ui-font-mono, monospace); font-size: 0.75rem; white-space: pre-wrap;
  overflow-wrap: anywhere; user-select: all; -webkit-user-select: all; }
.ke-project { border: 1px solid var(--ui-stroke-secondary, var(--ui-stroke-tertiary)); border-radius: 8px; min-width: 0; }
.ke-project-head { display: flex; align-items: center; gap: 8px; padding: 6px 8px; flex-wrap: wrap;
  border-bottom: 1px solid var(--ui-stroke-tertiary); }
.ke-project-closed .ke-project-head { border-bottom: none; }
.ke-project-title { font-weight: 600; font-size: 0.9375rem; color: var(--ui-text-primary); }
.ke-project-body { padding: 8px; display: flex; flex-direction: column; gap: 8px; }
.ke-project-action { margin-left: auto; }
.ke-story { border: 1px solid var(--ui-stroke-tertiary); border-left: 3px solid var(--ui-purple); border-radius: 8px;
  padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; user-select: text; -webkit-user-select: text; }
.ke-story-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.ke-story-title { font-weight: 600; }
.ke-story-working { display: flex; align-items: center; gap: 10px; }
.ke-spinner { flex: none; width: 16px; height: 16px; border-radius: 50%; border: 2px solid var(--ui-stroke-tertiary);
  border-top-color: var(--ui-purple); animation: ke-spin 0.8s linear infinite; }
@keyframes ke-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .ke-spinner { animation: ke-map-pulse 1.6s ease-in-out infinite; } }
.ke-options { display: flex; gap: 6px; flex-wrap: wrap; }
.ke-card-foot { display: flex; justify-content: space-between; align-items: center; gap: 8px; color: var(--ui-text-tertiary); font-size: 0.75rem; }
.ke-table { display: flex; flex-direction: column; }
.ke-tr { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(0, 0.8fr) minmax(0, 1.4fr); gap: 10px; padding: 7px 0;
  border-bottom: 1px solid var(--ui-stroke-tertiary); align-items: start; }
.ke-tr:last-child { border-bottom: none; }
.ke-runs { display: flex; flex-direction: column; gap: 10px; }
.ke-run { position: relative; display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--ui-stroke-tertiary); border-radius: 8px; min-width: 0; }
@property --ke-arc-angle { syntax: '<angle>'; inherits: false; initial-value: 0deg; }
.ke-arc { pointer-events: none; position: absolute; inset: -1px; border-radius: inherit; padding: 1.5px;
  background: conic-gradient(from var(--ke-arc-angle), transparent 0deg, var(--ui-green) 55deg, transparent 110deg);
  -webkit-mask: linear-gradient(black 0 0) content-box, linear-gradient(black 0 0);
  mask: linear-gradient(black 0 0) content-box, linear-gradient(black 0 0);
  -webkit-mask-composite: xor; mask-composite: exclude; animation: ke-arc-spin 2.2s linear infinite; }
@keyframes ke-arc-spin { to { --ke-arc-angle: 360deg; } }
@media (prefers-reduced-motion: reduce) { .ke-arc { animation: none; } }
.ke-run-title { display: flex; align-items: baseline; gap: 8px; color: var(--ui-text-primary); font-weight: 600; overflow-wrap: anywhere; }
.ke-run-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; }
.ke-run-field { min-width: 0; }
.ke-run-value { color: var(--ui-text-secondary); display: flex; flex-wrap: wrap; align-items: center; gap: 6px; overflow-wrap: anywhere; }
.ke-run-label { color: var(--ui-text-tertiary); font-size: 0.6875rem; text-transform: uppercase; letter-spacing: 0.04em; margin-bottom: 2px; }
.ke-run-now { padding: 8px 10px; border-left: 3px solid var(--ui-green); border-radius: 4px; background: color-mix(in srgb, var(--ui-green) 8%, transparent); }
.ke-run-text { color: var(--ui-text-primary); overflow-wrap: anywhere; }
.ke-th { color: var(--ui-text-tertiary); font-size: 0.6875rem; text-transform: uppercase; letter-spacing: 0.04em; padding-top: 0; }
.ke-cell { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.ke-cell-main { display: flex; gap: 6px; align-items: baseline; min-width: 0; }
.ke-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ke-sub { color: var(--ui-text-tertiary); font-size: 0.75rem; }
.ke-tl { display: flex; flex-direction: column; gap: 0; }
.ke-tl-row { display: grid; grid-template-columns: 12px minmax(0, 1fr) auto; gap: 8px; padding: 6px 0; align-items: baseline; }
.ke-kv { display: flex; justify-content: space-between; gap: 10px; padding: 3px 0; }
.ke-tone-red { color: var(--ui-red); }
.ke-tone-green { color: var(--ui-green); }
.ke-tone-amber { color: var(--ui-yellow); }
.ke-backdrop { position: absolute; inset: 0; background: color-mix(in srgb, var(--ui-bg-elevated) 55%, transparent); z-index: 20; }
.ke-drawer:focus { outline: none; }
.ke-drawer { position: absolute; top: 0; right: 0; bottom: 0; width: min(460px, 100%); z-index: 21; overflow: auto;
  background: var(--ui-bg-elevated); border-left: 1px solid var(--ui-stroke-secondary); display: flex; flex-direction: column; }
.ke-drawer-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; padding: 14px 16px;
  border-bottom: 1px solid var(--ui-stroke-tertiary); }
.ke-drawer-body { padding: 14px 16px 20px; display: flex; flex-direction: column; gap: 14px; }
.ke-label { color: var(--ui-text-tertiary); font-size: 0.6875rem; text-transform: uppercase; letter-spacing: 0.05em; }
.ke-reminder { white-space: pre-wrap; line-height: 1.45; padding: 10px 12px; border-radius: 8px;
  background: color-mix(in srgb, var(--ke-tone) 8%, transparent); border: 1px solid color-mix(in srgb, var(--ke-tone) 30%, transparent); }
.ke-opt-on { box-shadow: inset 0 0 0 1px var(--ui-yellow); color: var(--ui-yellow); }
.ke-result { padding: 8px 10px; border-radius: 6px; white-space: pre-wrap;
  background: color-mix(in srgb, var(--ke-tone) 10%, transparent); color: var(--ke-tone); }
.ke-details summary { cursor: pointer; color: var(--ui-text-secondary); }
.ke-cond { display: grid; grid-template-columns: 16px 90px minmax(0, 1fr); gap: 6px; padding: 3px 0; }
.ke-comment { border-left: 2px solid var(--ui-stroke-secondary); padding: 2px 0 2px 8px; }
.ke-error { padding: 40px 16px; }
.ke-tag { flex: none; }
.ke-head-toggle { display: flex; align-items: center; gap: 6px; }
.ke-section-closed .ke-section-head { border-bottom: none; }
.ke-proj-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(130px, 170px); gap: 10px; align-items: center;
  padding: 7px 0; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.ke-proj-row:last-child { border-bottom: none; }
.ke-note { font-size: 0.75rem; color: var(--ui-yellow); }
.ke-map-bar { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.ke-map-vp { position: relative; height: 520px; overflow: hidden; border-radius: 8px; border: 1px solid var(--ui-stroke-tertiary);
  background-color: var(--ui-bg-quaternary); background-image: radial-gradient(var(--ui-stroke-tertiary) 1px, transparent 1px);
  background-size: 20px 20px; cursor: grab; touch-action: none; user-select: none; }
.ke-map-vp.ke-dragging { cursor: grabbing; }
.ke-map-world { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
.ke-map-lane { position: absolute; left: 0; border-bottom: 1px dashed var(--ui-stroke-tertiary); }
.ke-map-lane-name { position: absolute; left: 10px; width: 92px; color: var(--ui-text-secondary); font-weight: 600;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ke-map-head { position: absolute; top: 12px; width: 200px; text-align: center; color: var(--ui-text-secondary); font-weight: 600; }
.ke-map-end { position: absolute; width: 150px; border: 1px dashed var(--ui-stroke-secondary); border-radius: 8px; padding: 10px;
  display: flex; align-items: center; text-align: center; color: var(--ui-text-tertiary); font-size: 0.75rem; }
.ke-map-svg { position: absolute; left: 0; top: 0; pointer-events: none; overflow: visible; }
.ke-map-svg path { fill: none; stroke: var(--ui-stroke-secondary); stroke-width: 1.5; transition: opacity 0.15s; }
.ke-map-svg path.ke-hot { stroke: var(--ui-text-primary); stroke-width: 2.5; }
.ke-map-card { position: absolute; width: 200px; height: 64px; padding: 6px 10px; border-radius: 8px; border: 1px solid var(--ke-tone);
  background: color-mix(in srgb, var(--ke-tone) 12%, var(--ui-bg-elevated)); color: var(--ui-text-primary); text-align: left;
  font: inherit; display: flex; flex-direction: column; justify-content: space-between; cursor: pointer; transition: opacity 0.15s; }
.ke-map-card:focus-visible { outline: 2px solid var(--ui-text-primary); outline-offset: 2px; }
.ke-map-done { color: var(--ui-text-tertiary); background: var(--ui-bg-quinary); }
.ke-map-you { border-width: 2px; }
.ke-map-dim { opacity: 0.22; }
.ke-map-title { font-size: 0.75rem; font-weight: 600; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.ke-map-meta { display: flex; justify-content: space-between; gap: 6px; font-size: 0.6875rem; white-space: nowrap; color: var(--ui-text-secondary); }
.ke-map-meta > span { overflow: hidden; text-overflow: ellipsis; }
.ke-map-you .ke-map-meta > span:last-child { color: var(--ui-yellow); font-weight: 600; }
.ke-map-pulse { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: var(--ui-green); margin-right: 4px;
  animation: ke-map-pulse 1.6s ease-in-out infinite; }
@keyframes ke-map-pulse { 50% { opacity: 0.25; } }
@media (prefers-reduced-motion: reduce) { .ke-map-pulse { animation: none; } }
.ke-map-zoom { position: absolute; right: 10px; bottom: 10px; display: flex; gap: 2px; align-items: center; padding: 3px; border-radius: 8px;
  background: var(--ui-bg-elevated); border: 1px solid var(--ui-stroke-tertiary); cursor: default; }
.ke-map-pct { min-width: 40px; text-align: center; color: var(--ui-text-secondary); font-size: 0.75rem; }
.ke-map-note { position: absolute; left: 10px; top: 10px; padding: 3px 8px; border-radius: 6px; background: var(--ui-bg-elevated);
  border: 1px solid var(--ui-stroke-tertiary); color: var(--ui-text-secondary); font-size: 0.75rem; pointer-events: none; }
.ke-map-panel { position: absolute; right: 10px; top: 10px; width: 250px; max-height: 440px; overflow: auto; padding: 8px 12px 12px;
  border-radius: 10px; background: var(--ui-bg-elevated); border: 1px solid var(--ui-stroke-secondary); cursor: default;
  display: flex; flex-direction: column; gap: 6px; line-height: 1.45; }
.ke-map-panel-title { font-weight: 600; overflow-wrap: anywhere; }
.ke-map-link { background: none; border: none; padding: 0; color: var(--ui-text-primary); text-decoration: underline; cursor: pointer;
  font: inherit; text-align: left; }
.ke-next { position: relative; display: flex; flex-direction: column; gap: 6px; }
.ke-next-lane { display: flex; flex-direction: column; align-items: stretch; gap: 4px; padding: 4px 2px 6px; }
.ke-next-now, .ke-next-tail, .ke-next-empty { flex: none; display: flex; align-items: center; padding: 6px 10px; border-radius: 8px;
  font-size: 0.75rem; }
.ke-next-now { border: 1px solid var(--ui-green); color: var(--ui-text-primary);
  background: color-mix(in srgb, var(--ui-green) 12%, var(--ui-bg-elevated)); font-weight: 600; }
.ke-next-tail, .ke-next-empty { border: 1px dashed var(--ui-stroke-secondary); color: var(--ui-text-tertiary); }
.ke-next-arrow { flex: none; align-self: center; line-height: 1; font-size: 0.75rem; color: var(--ui-text-tertiary); }
.ke-next-card { flex: none; display: flex; gap: 8px; align-items: flex-start; padding: 6px 10px; border-radius: 8px;
  border: 1px solid var(--ui-stroke-secondary); background: var(--ui-bg-elevated); color: var(--ui-text-primary); font: inherit;
  text-align: left; cursor: pointer; }
.ke-next-card:focus-visible { outline: 2px solid var(--ui-text-primary); outline-offset: 2px; }
.ke-next-num { flex: none; width: 18px; height: 18px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center;
  font-size: 0.6875rem; font-weight: 600; background: var(--ui-bg-quaternary); color: var(--ui-text-secondary); }
.ke-next-body { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.ke-next-title { font-size: 0.75rem; font-weight: 600; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.ke-next-meta { font-size: 0.6875rem; color: var(--ui-text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ke-next-note { font-size: 0.6875rem; color: var(--ui-text-tertiary); }
.ke-next .ke-map-panel { top: 0; }
.ke-next-invite { display: flex; align-items: center; justify-content: center; min-height: 60px; color: var(--ui-text-tertiary); text-align: center; }
.ke-map-invite { display: flex; align-items: center; justify-content: center; min-height: 140px; color: var(--ui-text-tertiary); text-align: center; }
@container (max-width: 900px) {
  .ke-cols { grid-template-columns: minmax(0, 1fr); }
  .ke-flow-grid { grid-template-columns: minmax(0, 1fr); }
  .ke-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .ke-wrap { padding: 12px 12px 24px; }
}
@container (max-width: 520px) {
  .ke-tr { grid-template-columns: minmax(0, 1fr); gap: 2px; }
  .ke-th { display: none; }
}
`

const TONE = {
  amber: { '--ke-tone': 'var(--ui-yellow)' },
  red: { '--ke-tone': 'var(--ui-red)' },
  green: { '--ke-tone': 'var(--ui-green)' },
  violet: { '--ke-tone': 'var(--ui-purple)' },
  neutral: { '--ke-tone': 'var(--ui-text-tertiary)' }
}

// -- small pieces -------------------------------------------------------------------------------
function Section({ title, count, tone, children, extra, closed }) {
  return jsxs('section', {
    className: closed ? 'ke-section ke-section-closed' : 'ke-section',
    style: TONE[tone] || TONE.neutral,
    children: [
      jsxs('div', {
        className: 'ke-section-head',
        children: [
          jsx('span', { className: 'ke-section-title', children: title }),
          count === undefined ? null : jsx('span', { className: 'ke-count', children: String(count) }),
          extra ? jsx('span', { style: { marginLeft: 'auto' }, children: extra }) : null
        ]
      }),
      closed ? null : jsx('div', { className: 'ke-section-body', children })
    ]
  })
}

function Metric({ label, value, tone, onClick }) {
  return jsxs('div', {
    className: 'ke-metric',
    style: Object.assign({}, TONE[tone] || TONE.neutral, onClick ? { cursor: 'pointer' } : null),
    onClick,
    children: [
      jsx('div', { className: 'ke-metric-value', children: String(value ?? 0) }),
      jsx('div', { className: 'ke-metric-label', children: label })
    ]
  })
}

function Empty({ text }) {
  return jsx('div', { className: 'ke-empty', children: text })
}

// -- board (project) status ---------------------------------------------------------------------
const STATUSES = ['active', 'suspended', 'done']
const STATUS_TONE = { suspended: 'amber', done: 'green' }

function isPaused(status) {
  return Boolean(status) && status !== 'active'
}

// The tag next to a board name: amber "Suspended", green "Done", nothing for an active board.
function StatusTag({ status, t }) {
  if (!isPaused(status)) {
    return null
  }

  return jsx('span', {
    className: 'ke-chip ke-chip-tone ke-tag',
    style: TONE[STATUS_TONE[status]] || TONE.neutral,
    children: t('ui.status.' + status)
  })
}

// -- needs you ----------------------------------------------------------------------------------
// Text with code in it. A ```fenced``` block, or `inline` code with a space in it (a command, a reply to
// type), becomes a block with a Copy button; short code without spaces (a card, branch or file name) stays
// inside the sentence. Parts: {kind: 'text' | 'inline' | 'block', text}.
function splitCode(text) {
  const parts = []
  const re = /```[a-zA-Z0-9_-]*\n?([\s\S]*?)```|`([^`\n]+)`/g
  const src = String(text || '')
  let last = 0
  let m

  while ((m = re.exec(src)) !== null) {
    if (m.index > last) {
      parts.push({ kind: 'text', text: src.slice(last, m.index) })
    }

    const fenced = m[1] !== undefined
    const code = (fenced ? m[1] : m[2]).replace(/\s+$/, '')

    if (code) {
      parts.push({ kind: fenced || /\s/.test(code.trim()) ? 'block' : 'inline', text: code.trim() })
    }

    last = re.lastIndex
  }

  if (last < src.length) {
    parts.push({ kind: 'text', text: src.slice(last) })
  }

  return parts
}

function CmdBlock({ text, t }) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    const clip = typeof navigator !== 'undefined' ? navigator.clipboard : null

    if (clip) {
      clip.writeText(text).then(() => setCopied(true), () => setCopied(false))
    }
  }

  return jsxs('div', {
    className: 'ke-cmd',
    children: [
      jsx('code', { children: text }),
      jsx(Button, { size: 'xs', variant: 'ghost', onClick: copy, children: t(copied ? 'ui.handoff.copied' : 'ui.handoff.copy') })
    ]
  })
}

// What the card asks, in full and selectable; each command in it is a block with its own Copy button.
function NeedText({ text, t }) {
  const parts = splitCode(text)

  return jsx('div', {
    className: 'ke-need',
    children: parts.map((p, i) =>
      p.kind === 'block'
        ? jsx(CmdBlock, { text: p.text, t }, i)
        : p.kind === 'inline'
          ? jsx('code', { className: 'ke-code', children: p.text }, i)
          : jsx('span', { children: p.text }, i)
    )
  })
}

// Cards per project, in the order the list already has: a project sits where its most urgent card was.
function groupByBoard(items) {
  const groups = new Map()

  for (const item of items) {
    const key = item.board || ''

    if (!groups.has(key)) {
      groups.set(key, { board: key, title: item.board_title || item.board_name || key, status: item.board_status, items: [] })
    }

    groups.get(key).items.push(item)
  }

  return Array.from(groups.values())
}

// One project's cards in a labelled box that folds; the folded projects are remembered under storeKey.
function useFolded(storeKey) {
  const [closed, setClosedState] = useState(() => {
    const saved = storageGet(storeKey, [])
    return Array.isArray(saved) ? saved : []
  })
  const toggle = board => {
    const next = closed.includes(board) ? closed.filter(b => b !== board) : closed.concat([board])
    setClosedState(next)
    storageSet(storeKey, next)
  }

  return [closed, toggle]
}

function ProjectBox({ group, count, open, onToggle, t, children, action }) {
  return jsxs('div', {
    className: 'ke-project' + (open ? '' : ' ke-project-closed'),
    children: [
      jsxs('div', {
        className: 'ke-project-head',
        children: [
          jsx(Button, {
            variant: 'ghost',
            size: 'xs',
            'aria-expanded': open,
            onClick: onToggle,
            children: jsxs('span', {
              className: 'ke-head-toggle',
              children: [
                jsx(Codicon, { name: open ? 'chevron-down' : 'chevron-right' }),
                jsx('span', { className: 'ke-project-title', children: group.title })
              ]
            })
          }),
          jsx(StatusTag, { status: group.status, t }),
          jsx('span', { className: 'ke-muted', children: count }),
          action ? jsx('span', { className: 'ke-project-action', children: action }) : null
        ]
      }),
      open ? jsx('div', { className: 'ke-project-body', children }) : null
    ]
  })
}

function NeedCard({ item, t, onOpen, onExplain, inProject }) {
  const paused = isPaused(item.board_status)

  if (item.kind === 'guard_held') {
    return jsxs('div', {
      className: 'ke-card',
      style: paused ? TONE.neutral : TONE.red,
      children: [
        jsxs('div', {
          className: 'ke-card-top',
          children: [
            jsx('span', { className: 'ke-card-title', title: item.title, children: item.title || item.board_title }),
            jsx('span', { className: 'ke-muted', children: t('ui.needs.ago', { age: item.age_text || ageText(t, item.age_s) }) })
          ]
        }),
        jsxs('div', {
          className: 'ke-chips',
          children: [
            inProject ? null : jsx('span', { className: 'ke-chip', children: item.board_title }),
            inProject ? null : jsx(StatusTag, { status: item.board_status, t }),
            jsx('span', { className: 'ke-chip ke-chip-tone', children: t('ui.needs.guard') }),
            item.assignee ? jsx('span', { className: 'ke-chip', children: item.assignee }) : null,
            item.held_behind_count
              ? jsx('span', { className: 'ke-chip', children: plural(t, 'ui.needs.blocks', item.held_behind_count) })
              : null
          ]
        }),
        jsx(NeedText, { text: item.need, t }),
        jsx('div', { className: 'ke-sub', children: jsx('code', { children: item.release }) }),
        item.last_error
          ? jsx('div', { className: 'ke-sub', title: item.last_error, children: t('ui.needs.guard_error', { error: item.last_error }) })
          : null,
        item.held_behind_count && onExplain
          ? jsx('div', {
              className: 'ke-card-foot',
              children: jsx('span', {
                className: 'ke-card-actions',
                children: jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onExplain(item), children: t('ui.chain.explain') })
              })
            })
          : null
      ]
    })
  }

  if (item.kind === 'infra_exhausted') {
    return jsxs('div', {
      className: 'ke-card',
      style: paused ? TONE.neutral : TONE.red,
      children: [
        jsxs('div', {
          className: 'ke-card-top',
          children: [
            jsx('span', { className: 'ke-card-title', title: item.title, children: item.title || item.board_title }),
            jsx('span', { className: 'ke-muted', children: t('ui.needs.ago', { age: item.age_text || ageText(t, item.age_s) }) })
          ]
        }),
        jsxs('div', {
          className: 'ke-chips',
          children: [
            inProject ? null : jsx('span', { className: 'ke-chip', children: item.board_title }),
            inProject ? null : jsx(StatusTag, { status: item.board_status, t }),
            jsx('span', { className: 'ke-chip ke-chip-tone', children: t('ui.needs.exhausted') }),
            item.held_behind_count
              ? jsx('span', { className: 'ke-chip', children: plural(t, 'ui.needs.blocks', item.held_behind_count) })
              : null
          ]
        }),
        jsx(NeedText, { text: item.need, t }),
        jsxs('div', {
          className: 'ke-card-foot',
          children: [
            jsx('span', { children: item.attempts_text }),
            jsxs('span', {
              className: 'ke-card-actions',
              children: [
                item.held_behind_count && onExplain
                  ? jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onExplain(item), children: t('ui.chain.explain') })
                  : null,
                jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onOpen(item, null), children: t('ui.needs.details') })
              ]
            })
          ]
        })
      ]
    })
  }

  const reminder = paused
    ? t('ui.needs.reminders_paused')
    : item.reminder_sent
    ? t('ui.needs.reminder_sent', { age: item.next_reminder_text || ageText(t, item.next_reminder_in_s) })
    : item.next_reminder_in_s > 0
      ? t('ui.needs.reminder_next', { age: item.next_reminder_text || ageText(t, item.next_reminder_in_s) })
      : t('ui.needs.reminder_overdue')

  return jsxs('div', {
    className: 'ke-card',
    style: paused ? TONE.neutral : TONE.amber,
    children: [
      jsxs('div', {
        className: 'ke-card-top',
        children: [
          jsx('span', { className: 'ke-card-title', title: item.title, children: item.title || item.board_title }),
          jsx('span', { className: 'ke-muted', children: t('ui.needs.ago', { age: item.age_text || ageText(t, item.age_s) }) })
        ]
      }),
      jsxs('div', {
        className: 'ke-chips',
        children: [
          inProject ? null : jsx('span', { className: 'ke-chip', title: item.board_title, children: item.board_title }),
          inProject ? null : jsx(StatusTag, { status: item.board_status, t }),
          item.held_behind_count
            ? jsx('span', { className: 'ke-chip ke-chip-tone', children: plural(t, 'ui.needs.blocks', item.held_behind_count) })
            : null,
          item.route ? jsx('span', { className: 'ke-chip', title: item.route_text, children: t('ui.handoff.mark_on') }) : null
        ]
      }),
      jsx(NeedText, { text: item.need, t }),
      item.covers && item.covers.length
        ? jsxs('div', {
            className: 'ke-sub',
            children: [
              t('ui.needs.covers', { list: '' }),
              item.covers.map(c =>
                jsx(
                  Button,
                  {
                    size: 'xs',
                    variant: 'chip',
                    title: c.task_id + ' — ' + c.title,
                    onClick: () => onOpen({ board: item.board, task_id: c.task_id }, null),
                    children: c.title || c.task_id
                  },
                  c.task_id
                )
              )
            ]
          })
        : null,
      item.options && item.options.length
        ? jsx('div', {
            className: 'ke-options',
            children: item.options.map(opt =>
              jsx(
                Button,
                {
                  size: 'xs',
                  variant: 'chip',
                  title: opt.letter + ' — ' + opt.label,
                  onClick: () => onOpen(item, opt.letter),
                  children: opt.letter + ' — ' + opt.label
                },
                opt.letter
              )
            )
          })
        : null,
      jsxs('div', {
        className: 'ke-card-foot',
        children: [
          jsx('span', { children: reminder }),
          jsxs('span', {
            className: 'ke-card-actions',
            children: [
              item.held_behind_count && onExplain
                ? jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onExplain(item), children: t('ui.chain.explain') })
                : null,
              jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onOpen(item, null), children: t('ui.needs.details') })
            ]
          })
        ]
      })
    ]
  })
}

// "Explain this project's blocks": the model's account of every card of the project that waits on you.
function StoryPanel({ board, t, onClose, onBusy }) {
  const story = useQuery({
    queryKey: [ID, 'story', board],
    queryFn: () => api('/story?board=' + encodeURIComponent(board)),
    refetchInterval: arg => {
      const d = arg && arg.state ? arg.state.data : arg // the query (react-query 5) or its data (4)
      return d && d.state === 'working' ? 3000 : false
    },
    refetchOnWindowFocus: false,
    retry: 1
  })
  const data = story.data
  const busy = !story.isError && (!data || data.state === 'working')
  let body

  useEffect(() => {
    if (onBusy) {
      onBusy(busy)
    }
  }, [busy])

  if (story.isError || (data && data.state === 'error')) {
    body = jsx('div', { className: 'ke-sub', children: t('ui.story.error') })
  } else if (busy) {
    body = jsxs('div', {
      className: 'ke-story-working',
      role: 'status',
      'aria-busy': true,
      children: [
        jsx('span', { className: 'ke-spinner', 'aria-hidden': true }),
        jsxs('div', {
          children: [
            jsx('div', { children: t('ui.story.working') }),
            jsx('div', { className: 'ke-sub', children: t('ui.story.working_hint') })
          ]
        })
      ]
    })
  } else if (data.state === 'empty') {
    body = jsx('div', { className: 'ke-sub', children: t('ui.needs.empty') })
  } else {
    body = jsxs(Fragment, {
      children: [
        jsx(NeedText, { text: data.text, t }),
        jsx('div', { className: 'ke-sub', children: t('ui.story.note', { age: ageText(t, data.age_s) }) })
      ]
    })
  }

  return jsxs('div', {
    className: 'ke-story',
    children: [
      jsxs('div', {
        className: 'ke-story-head',
        children: [
          jsx('span', { className: 'ke-story-title', children: t('ui.story.title') }),
          jsx(Button, { size: 'xs', variant: 'ghost', onClick: onClose, children: t('ui.story.close') })
        ]
      }),
      body
    ]
  })
}

function NeedsYou({ items, t, onOpen, onExplain }) {
  const waits = items.filter(i => i.kind === 'human_wait').length
  const [closed, toggle] = useFolded('needsClosed')
  const [story, setStory] = useState(null) // the board whose story is open
  const [storyBusy, setStoryBusy] = useState(false) // its story is still being written

  return jsx(Section, {
    title: t('ui.section.needs_you'),
    count: waits,
    tone: 'amber',
    children: items.length
      ? groupByBoard(items).map(group =>
          jsx(
            ProjectBox,
            {
              group,
              count: plural(t, 'ui.needs.project_count', group.items.length),
              open: !closed.includes(group.board),
              onToggle: () => toggle(group.board),
              t,
              action: jsx(Button, {
                size: 'xs',
                variant: 'ghost',
                'aria-pressed': story === group.board,
                'aria-busy': story === group.board && storyBusy,
                onClick: () => {
                  setStory(story === group.board ? null : group.board)
                  if (closed.includes(group.board)) toggle(group.board)
                },
                children: t('ui.story.button')
              }),
              children: [
                story === group.board
                  ? jsx(StoryPanel, { board: group.board, t, onClose: () => setStory(null), onBusy: setStoryBusy }, 'story')
                  : null,
                ...group.items.map(item =>
                  jsx(NeedCard, { item, t, onOpen, onExplain, inProject: true }, item.board + '/' + item.task_id)
                )
              ]
            },
            group.board
          )
        )
      : jsx(Empty, { text: t('ui.needs.empty') })
  })
}

// Waits answered and handed off to an interactive session: how long each waits there, and whether it was picked up.
function HandoffCard({ item, t, onOpen }) {
  const h = item.handoff
  const late = !h.received && h.alerted

  return jsxs('div', {
    className: 'ke-card',
    style: late ? TONE.red : h.received ? TONE.green : TONE.amber,
    children: [
      jsxs('div', {
        className: 'ke-card-top',
        children: [
          jsx('span', { className: 'ke-card-title', title: item.title, children: item.title || item.board_title }),
          jsx('span', { className: 'ke-muted', children: t('ui.handoff.since', { age: h.age_text || ageText(t, h.age_s) }) })
        ]
      }),
      jsxs('div', {
        className: 'ke-chips',
        children: [
          jsx('span', { className: 'ke-chip', title: item.board_title, children: item.board_title }),
          h.target ? jsx('span', { className: 'ke-chip', children: t('ui.handoff.to', { target: h.target }) }) : null,
          jsx('span', { className: h.received ? 'ke-chip' : 'ke-chip ke-chip-tone', children: h.received_text })
        ]
      }),
      jsx(NeedText, { text: h.reason_text, t }),
      jsx('div', {
        className: 'ke-card-foot',
        children: jsx('span', {
          className: 'ke-card-actions',
          children: jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => onOpen(item, null), children: t('ui.needs.details') })
        })
      })
    ]
  })
}

function Handoffs({ items, t, onOpen }) {
  if (!items.length) {
    return null
  }

  return jsx(Section, {
    title: t('ui.section.handoffs'),
    count: items.length,
    tone: items.some(i => !i.handoff.received && i.handoff.alerted) ? 'red' : 'amber',
    children: items.map(item => jsx(HandoffCard, { item, t, onOpen }, item.board + '/' + item.task_id))
  })
}

// Items of suspended / done boards: a collapsed section (the open state is remembered per viewer).
function SuspendedProjects({ items, t, onOpen, onExplain }) {
  const [open, setOpenState] = useState(() => storageGet('suspendedOpen', false) === true)

  if (!items.length) {
    return null
  }

  const toggle = () => {
    setOpenState(!open)
    storageSet('suspendedOpen', !open)
  }
  const projects = new Set(items.map(item => item.board)).size // projects, like the Telegram panel line

  return jsxs('section', {
    className: open ? 'ke-section' : 'ke-section ke-section-closed',
    style: TONE.neutral,
    children: [
      jsx('div', {
        className: 'ke-section-head',
        children: jsx(Button, {
          variant: 'ghost',
          size: 'xs',
          'aria-expanded': open,
          onClick: toggle,
          children: jsxs('span', {
            className: 'ke-head-toggle',
            children: [
              jsx(Codicon, { name: open ? 'chevron-down' : 'chevron-right' }),
              jsx('span', { className: 'ke-section-title', children: t('ui.section.suspended') + ' (' + projects + ')' })
            ]
          })
        })
      }),
      open
        ? jsx('div', {
            className: 'ke-section-body',
            children: items.map(item => jsx(NeedCard, { item, t, onOpen, onExplain }, item.board + '/' + item.task_id))
          })
        : null
    ]
  })
}

// The "Projects" panel: every board with a status selector. A change POSTs /board-status and refreshes.
function Projects({ boards, t, onClose }) {
  const queryClient = useQueryClient()
  const [local, setLocal] = useState({}) // board -> status chosen here, until the overview shows it
  const [busy, setBusy] = useState({})
  const [error, setError] = useState(null)

  useEffect(() => {
    const stale = Object.keys(local).filter(b => boards.some(row => row.board === b && row.status === local[b]))

    if (stale.length) {
      setLocal(prev => {
        const next = { ...prev }
        stale.forEach(b => delete next[b])

        return next
      })
    }
  }, [boards])

  const change = (board, status) => {
    setLocal(prev => ({ ...prev, [board]: status }))
    setBusy(prev => ({ ...prev, [board]: true }))
    setError(null)
    api('/board-status', { method: 'POST', body: { board, status } })
      .then(() => {
        queryClient.invalidateQueries({ queryKey: [ID, 'overview'] })
        queryClient.invalidateQueries({ queryKey: [ID, 'count'] })
      })
      .catch(err => {
        setLocal(prev => {
          const next = { ...prev }
          delete next[board]

          return next
        })
        setError(t('ui.projects.failed', { error: String((err && err.message) || err) }))
      })
      .finally(() =>
        setBusy(prev => {
          const next = { ...prev }
          delete next[board]

          return next
        })
      )
  }

  return jsx(Section, {
    title: t('ui.projects.title'),
    tone: 'violet',
    extra: jsx(Button, {
      variant: 'ghost',
      size: 'icon-xs',
      'aria-label': t('ui.drawer.close'),
      title: t('ui.drawer.close'),
      onClick: onClose,
      children: jsx(Codicon, { name: 'close' })
    }),
    children: jsxs(Fragment, {
      children: [
        jsx('div', {
          className: 'ke-table',
          children: boards.map(row => {
            const value = local[row.board] || row.status

            return jsxs(
              'div',
              {
                className: 'ke-proj-row',
                children: [
                  jsxs('div', {
                    style: { minWidth: 0 },
                    children: [
                      jsx('div', { className: 'ke-ellipsis', title: row.board_title, children: row.board_title }),
                      isPaused(value)
                        ? jsx('div', { className: 'ke-note', children: t('ui.projects.note') })
                        : jsx('div', { className: 'ke-sub ke-ellipsis', children: row.board })
                    ]
                  }),
                  jsx(Select, {
                    value,
                    disabled: Boolean(busy[row.board]),
                    onValueChange: next => {
                      if (next && next !== value) {
                        change(row.board, next)
                      }
                    },
                    children: [
                      jsx(SelectTrigger, { 'aria-label': row.board_title, children: jsx(SelectValue, {}) }, 'trigger'),
                      jsx(
                        SelectContent,
                        { children: STATUSES.map(st => jsx(SelectItem, { value: st, children: t('ui.status.' + st) }, st)) },
                        'content'
                      )
                    ]
                  })
                ]
              },
              row.board
            )
          })
        }),
        error ? jsx('div', { className: 'ke-result', style: TONE.red, children: error }) : null
      ]
    })
  })
}

// -- running ------------------------------------------------------------------------------------
function RunField({ label, children }) {
  return jsxs('div', {
    className: 'ke-run-field',
    children: [jsx('div', { className: 'ke-run-label', children: label }), jsx('div', { className: 'ke-run-value', children })]
  })
}

function Running({ rows, t }) {
  const [closed, toggle] = useFolded('runClosed')
  const groups = groupByBoard(rows)

  return jsx(Section, {
    title: t('ui.section.running'),
    count: rows.length,
    tone: 'green',
    children: rows.length
      ? groups.map(group =>
          jsx(
            ProjectBox,
            {
              group,
              count: plural(t, 'ui.running.project_count', group.items.length),
              open: !closed.includes(group.board),
              onToggle: () => toggle(group.board),
              t,
              children: jsx(RunCards, { rows: group.items, t })
            },
            group.board
          )
        )
      : jsx(Empty, { text: t('ui.running.empty') })
  })
}

// The running cards of one project (the box above already names the project).
function RunCards({ rows, t }) {
  return jsx('div', {
          className: 'ke-runs',
          children: rows.map(r => {
            const now = r.current_task || { text: r.last_activity.text, ai: false, age_s: null }
            const age = now.age_s !== null && now.age_s !== undefined ? now.age_s : r.last_activity.age_s
            return jsxs(
              'div',
              {
                className: 'ke-run',
                children: [
                  jsx('span', { className: 'ke-arc', 'aria-hidden': true }),
                  jsxs('div', {
                    className: 'ke-run-title',
                    children: [jsx('span', { className: 'ke-dot ke-dot-green' }), jsx('span', { children: r.title })]
                  }),
                  jsxs('div', {
                    className: 'ke-run-fields',
                    children: [
                      jsx(RunField, { label: t('ui.running.profile'), children: r.profile || '—' }),
                      jsx(RunField, { label: t('ui.running.since'), children: ageText(t, r.since_s) })
                    ]
                  }),
                  jsxs('div', {
                    className: 'ke-run-now',
                    children: [
                      jsx('div', { className: 'ke-run-label', children: t('ui.running.task') }),
                      jsx('div', { className: 'ke-run-text', children: now.text }),
                      now.ai ? null : jsx('div', { className: 'ke-sub', children: t('ui.now.raw') })
                    ]
                  }),
                  jsx('div', {
                    className: 'ke-sub',
                    children:
                      t('ui.running.activity', { age: ageText(t, age) }) +
                      (r.last_activity.heartbeat_age_s !== null && r.last_activity.heartbeat_age_s !== undefined
                        ? ' · ' + t('ui.activity.heartbeat', { age: ageText(t, r.last_activity.heartbeat_age_s) })
                        : '')
                  })
                ]
              },
              r.board + '/' + r.task_id
            )
          })
        })
}

// -- coordinator timeline -----------------------------------------------------------------------
// "Explain the block": where the block starts and what it holds back, in the timeline's place.
function BlockChain({ target, t, onClose }) {
  const chain = useQuery({
    queryKey: [ID, 'chain', target.board, target.task_id],
    queryFn: () =>
      api('/chain?board=' + encodeURIComponent(target.board) + '&task_id=' + encodeURIComponent(target.task_id)),
    refetchInterval: POLL_MS,
    retry: false
  })
  const data = chain.data

  const node = (n, root) =>
    jsxs(
      'div',
      {
        className: root ? 'ke-chain-node ke-chain-root' : 'ke-chain-node',
        children: [
          root ? jsx('span', { className: 'ke-chain-start', children: t('ui.chain.starts_here') }) : null,
          jsx('span', { className: 'ke-chain-name', title: n.title, children: n.short }),
          jsx('span', { className: 'ke-sub', children: [n.status, n.assignee].filter(Boolean).join(' · ') }),
          n.also_waits_on.length
            ? jsx('span', { className: 'ke-sub', children: t('ui.chain.also', { names: n.also_waits_on.join(', ') }) })
            : null
        ]
      },
      n.task_id
    )

  return jsx(Section, {
    title: t('ui.chain.title'),
    tone: 'amber',
    extra: jsx(Button, {
      variant: 'ghost',
      size: 'icon-xs',
      title: t('ui.chain.back'),
      'aria-label': t('ui.chain.back'),
      onClick: onClose,
      children: jsx(Codicon, { name: 'close' })
    }),
    children: !data
      ? jsx('div', { className: 'ke-muted', children: chain.isLoading ? t('ui.loading') : t('ui.chain.empty') })
      : jsxs(Fragment, {
          children: [
            jsx('div', { className: 'ke-chain-summary', children: data.summary }),
            jsx('div', {
              children: data.levels.map((row, i) =>
                jsxs(
                  Fragment,
                  {
                    children: [
                      i ? jsx('div', { className: 'ke-chain-arrow', children: '↓' }) : null,
                      jsx('div', { className: 'ke-chain-row', children: row.map(n => node(n, i === 0)) })
                    ]
                  },
                  i
                )
              )
            }),
            data.held_count ? null : jsx(Empty, { text: t('ui.chain.empty') })
          ]
        })
  })
}

function Timeline({ entries, t, nowS }) {
  return jsx(Section, {
    title: t('ui.section.timeline'),
    tone: 'violet',
    children: entries.length
      ? jsx('div', {
          className: 'ke-tl',
          children: entries.map((e, i) =>
            jsxs(
              'div',
              {
                className: 'ke-tl-row',
                children: [
                  jsx('span', { className: 'ke-dot ke-dot-violet' }),
                  jsxs('div', {
                    style: { minWidth: 0 },
                    children: [
                      jsx('div', { children: e.text }),
                      e.title || e.board
                        ? jsx('div', {
                            className: 'ke-sub ke-ellipsis',
                            title: e.title,
                            children: [e.title, e.board].filter(Boolean).join(' · ')
                          })
                        : null
                    ]
                  }),
                  jsx('span', { className: 'ke-sub', children: t('ui.needs.ago', { age: ageText(t, nowS - e.ts) }) })
                ]
              },
              e.kind + ':' + e.ts + ':' + i
            )
          )
        })
      : jsx(Empty, { text: t('ui.timeline.empty') })
  })
}

// -- infrastructure -----------------------------------------------------------------------------
function Incident({ incident, t }) {
  const state = incident.resolved
    ? t('ui.incident.resolved')
    : incident.ongoing
      ? t('ui.incident.ongoing', { age: ageText(t, incident.last_s) })
      : t('ui.incident.quiet', { age: ageText(t, incident.last_s) })
  const cards = incident.cards.map(c =>
    jsxs(
      'div',
      {
        className: 'ke-sub',
        children: [
          jsx('div', {
            children:
              [c.board_title, c.title].filter(Boolean).join(' · ') +
              ' — ' +
              t('ui.incident.card', { count: c.count, age: ageText(t, c.last_s) }) +
              (c.status ? ' · ' + t('ui.incident.status', { status: c.status }) : '')
          }),
          c.retained ? jsx('div', { children: t('ui.incident.retained') }) : null,
          c.last_error ? jsx('div', { title: c.last_error, children: t('ui.incident.error', { error: c.last_error }) }) : null
        ]
      },
      c.board + '/' + c.task_id
    )
  )
  return jsxs('div', {
    className: 'ke-card',
    style: incident.resolved ? TONE.neutral : TONE.red,
    children: [
      jsx('div', { className: 'ke-card-title', children: t('ui.incident.title') }),
      jsx('div', { className: 'ke-need', children: t('ui.incident.text', { n: incident.exits, window: incident.window_text }) }),
      jsx('div', { children: cards }),
      jsx('div', { className: 'ke-need', children: state }),
      jsx('div', { className: 'ke-sub', children: t('ui.incident.clears', { age: ageText(t, incident.clears_in_s) }) })
    ]
  })
}

function Infra({ infra, t }) {
  const path = infra.telegram_path
  const pathText = !infra.telegram_token
    ? t('ui.infra.telegram.no_token')
    : path
      ? t('ui.infra.telegram.' + path)
      : t('ui.infra.telegram.none')
  const kv = (label, value, cls) =>
    jsxs('div', {
      className: 'ke-kv',
      children: [jsx('span', { className: 'ke-muted', children: label }), jsx('span', { className: cls || '', children: value })]
    })

  return jsx(Section, {
    title: t('ui.section.infra'),
    tone: infra.systemic_alert_active || infra.budget_exhausted.length ? 'red' : 'neutral',
    children: jsxs(Fragment, {
      children: [
        infra.incident ? jsx(Incident, { incident: infra.incident, t }) : null,
        kv(t('ui.infra.recent'), String(infra.recent_infra_exits_1h), infra.recent_infra_exits_1h ? 'ke-tone-red' : ''),
        kv(
          t('ui.infra.systemic'),
          infra.systemic_alert_active ? t('ui.infra.systemic.on') : t('ui.infra.systemic.off'),
          infra.systemic_alert_active ? 'ke-tone-red' : 'ke-tone-green'
        ),
        kv(t('ui.infra.telegram'), pathText, path === 'ip' ? 'ke-tone-amber' : infra.telegram_ok ? 'ke-tone-green' : ''),
        jsx('div', { className: 'ke-label', style: { marginTop: 4 }, children: t('ui.infra.budget') }),
        infra.budget_exhausted.length
          ? infra.budget_exhausted.map(row =>
              jsxs(
                'div',
                {
                  className: 'ke-cell-main',
                  children: [
                    jsx('span', { className: 'ke-dot ke-dot-red' }),
                    jsx('span', { className: 'ke-ellipsis', title: row.title, children: row.title }),
                    jsx('span', { className: 'ke-sub', children: row.board + ' · ' + plural(t, 'ui.infra.attempts', row.attempts) })
                  ]
                },
                row.board + '/' + row.task_id
              )
            )
          : jsx('div', { className: 'ke-sub', children: t('ui.infra.budget.none') })
      ]
    })
  })
}

// -- detail drawer ------------------------------------------------------------------------------
function Conditions({ list, t }) {
  return jsxs('details', {
    className: 'ke-details',
    children: [
      jsx('summary', { children: t('ui.drawer.conditions') }),
      jsx('div', {
        style: { marginTop: 6 },
        children: list.map(c =>
          jsxs(
            'div',
            {
              className: 'ke-cond',
              children: [
                jsx('span', { className: c.ok ? 'ke-tone-green' : c.warn ? 'ke-tone-amber' : 'ke-tone-red', children: c.ok ? '✓' : c.warn ? '⚠' : '✗' }),
                jsx('span', { className: 'ke-muted', children: c.name }),
                jsx('span', { style: { minWidth: 0, overflowWrap: 'anywhere' }, children: c.text })
              ]
            },
            c.name
          )
        )
      })
    ]
  })
}

function Comments({ list, t }) {
  return jsxs('div', {
    style: { display: 'flex', flexDirection: 'column', gap: 8 },
    children: [
      jsx('div', { className: 'ke-label', children: t('ui.drawer.comments') }),
      list.length
        ? list.map((c, i) =>
            jsxs(
              'div',
              {
                className: 'ke-comment',
                children: [
                  jsx('div', { className: 'ke-sub', children: c.author + ' · ' + t('ui.needs.ago', { age: ageText(t, c.age_s) }) }),
                  jsx('div', { style: { overflowWrap: 'anywhere' }, children: c.body })
                ]
              },
              c.ts + ':' + i
            )
          )
        : jsx('div', { className: 'ke-sub', children: t('ui.drawer.no_comments') })
    ]
  })
}

const RESULT_TONE = { resolved: 'green', handed_off: 'amber', noted: 'amber', ambiguous: 'amber', changed: 'red', not_found: 'red', error: 'red' }

function Drawer({ target, t, onClose }) {
  const queryClient = useQueryClient()
  const detail = useQuery({
    queryKey: [ID, 'item', target.board, target.task_id],
    queryFn: () =>
      api('/item?board=' + encodeURIComponent(target.board) + '&task_id=' + encodeURIComponent(target.task_id)),
    retry: false
  })
  const [choice, setChoice] = useState(target.option || null)
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const [result, setResult] = useState(null)
  const [copied, setCopied] = useState(false)

  // Escape is handled on the drawer itself (focused when it opens), never on the window: an Escape that
  // closes the palette or a popover over the page must not also close the drawer.
  const drawerRef = useRef(null)

  useEffect(() => {
    if (drawerRef.current && typeof drawerRef.current.focus === 'function') {
      drawerRef.current.focus()
    }
  }, [])

  const onDrawerKeyDown = event => {
    if (event.key === 'Escape' && !event.defaultPrevented) {
      event.preventDefault()
      onClose()
    }
  }

  const item = detail.data
  const human = item && item.kind === 'human_wait'
  const canSend = human && !sending && (choice || text.trim())

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: [ID, 'overview'] })
    queryClient.invalidateQueries({ queryKey: [ID, 'count'] })
    queryClient.invalidateQueries({ queryKey: [ID, 'item', target.board, target.task_id] })
  }

  // "run outside a worker": the next answer hands the card off instead of unblocking it
  const toggleOutside = () => {
    api('/outside', { method: 'POST', body: { board: item.board, task_id: item.task_id, on: !item.outside_marked } })
      .then(refresh)
      .catch(error => setResult({ result: 'error', message: t('ui.answer.failed', { error: String((error && error.message) || error) }) }))
  }

  const copyInstruction = () => {
    const clip = typeof navigator !== 'undefined' ? navigator.clipboard : null

    if (clip && result && result.instruction) {
      clip.writeText(result.instruction).then(() => setCopied(true), () => setCopied(false))
    }
  }

  const send = force => {
    if (!canSend) {
      return
    }

    setSending(true)
    setResult(null)
    setCopied(false)
    const body = { board: item.board, task_id: item.task_id, version: item.version }

    if (force === true) {
      body.force_worker = true
    }

    if (choice) {
      body.option = choice
    } else {
      body.text = text.trim()
    }

    api('/answer', { method: 'POST', body })
      .then(res => {
        queryClient.invalidateQueries({ queryKey: [ID, 'overview'] })
        queryClient.invalidateQueries({ queryKey: [ID, 'count'] })

        if (res.result === 'resolved') {
          host.notify({ kind: 'success', message: res.message })
          onClose()

          return
        }

        queryClient.invalidateQueries({ queryKey: [ID, 'item', target.board, target.task_id] })
        setResult(res)

        if (res.result === 'noted') {
          setText('')
        }
      })
      .catch(error => setResult({ result: 'error', message: t('ui.answer.failed', { error: String((error && error.message) || error) }) }))
      .finally(() => setSending(false))
  }

  let body

  if (detail.isLoading) {
    body = jsx('div', { className: 'ke-muted', children: t('ui.loading') })
  } else if (detail.error || !item) {
    body = jsx('div', { className: 'ke-result', style: TONE.red, children: t('ui.answer.not_found') })
  } else {
    const tone = human ? 'amber' : 'red'
    const meta = [
      t('ui.needs.ago', { age: item.age_text || ageText(t, item.age_s) }),
      item.held_behind_count ? plural(t, 'ui.needs.blocks', item.held_behind_count) : null,
      human ? t('ui.drawer.stage', { stage: item.stage_text }) : item.attempts_text
    ].filter(Boolean)

    body = jsxs(Fragment, {
      children: [
        jsxs('div', {
          children: [
            jsx('div', { className: 'ke-label', children: t('ui.drawer.why') }),
            jsx('div', { className: 'ke-reminder', style: { ...TONE[tone], marginTop: 6 }, children: item.reminder_text }),
            jsx('div', { className: 'ke-sub', style: { marginTop: 6 }, children: meta.join(' · ') })
          ]
        }),
        human && item.options && item.options.length
          ? jsxs('div', {
              children: [
                jsx('div', { className: 'ke-label', children: t('ui.drawer.options') }),
                jsx('div', {
                  className: 'ke-options',
                  style: { marginTop: 6 },
                  children: item.options.map(opt =>
                    jsx(
                      Button,
                      {
                        size: 'sm',
                        variant: 'chip',
                        className: choice === opt.letter ? 'ke-opt-on' : undefined,
                        'aria-pressed': choice === opt.letter,
                        onClick: () => {
                          setChoice(choice === opt.letter ? null : opt.letter)
                          setText('')
                        },
                        children: opt.letter + ' — ' + opt.label
                      },
                      opt.letter
                    )
                  )
                })
              ]
            })
          : null,
        human && item.covered_by
          ? jsx('div', {
              className: 'ke-result',
              style: TONE.neutral,
              children: t('ui.drawer.covered_by', { card: item.covered_by.task_id, title: item.covered_by.title })
            })
          : null,
        human
          ? jsxs('div', {
              style: { display: 'flex', flexDirection: 'column', gap: 6 },
              children: [
                jsx('div', { className: 'ke-label', children: t('ui.drawer.reply') }),
                item.route && !item.handoff
                  ? jsx('div', { className: 'ke-result', style: TONE.amber, children: t('ui.handoff.route', { reason: item.route_text }) })
                  : null,
                item.handoff
                  ? jsx('div', {
                      className: 'ke-result',
                      style: item.handoff.received ? TONE.green : TONE.amber,
                      children: [
                        t('ui.handoff.since', { age: item.handoff.age_text }),
                        item.handoff.target ? t('ui.handoff.to', { target: item.handoff.target }) : null,
                        item.handoff.received_text
                      ].filter(Boolean).join(' · ')
                    })
                  : null,
                jsx(Textarea, {
                  rows: 4,
                  value: text,
                  maxLength: 4000,
                  placeholder:
                    item.options && item.options.length
                      ? t('ui.drawer.reply_hint_options')
                      : t('ui.drawer.reply_hint', { word: item.reply_hint }),
                  onChange: event => {
                    setText(event.target.value)

                    if (event.target.value) {
                      setChoice(null)
                    }
                  },
                  onKeyDown: event => {
                    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                      send(false)
                    }
                  }
                }),
                jsxs('div', {
                  style: { display: 'flex', justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' },
                  children: [
                    jsx(Button, {
                      variant: 'ghost',
                      size: 'sm',
                      onClick: toggleOutside,
                      children: item.outside_marked ? t('ui.handoff.mark_off') : t('ui.handoff.mark_on')
                    }),
                    item.route
                      ? jsx(Button, { variant: 'ghost', size: 'sm', disabled: !canSend, onClick: () => send(true), children: t('ui.handoff.force') })
                      : null,
                    jsx(Button, { variant: 'ghost', size: 'sm', onClick: onClose, children: t('ui.drawer.close') }),
                    jsx(Button, {
                      size: 'sm',
                      disabled: !canSend,
                      onClick: () => send(false),
                      children: sending ? t('ui.drawer.sending') : t('ui.drawer.send')
                    })
                  ]
                }),
                result
                  ? jsx('div', { className: 'ke-result', style: TONE[RESULT_TONE[result.result] || 'neutral'], children: result.message })
                  : null,
                result && result.result === 'handed_off' && result.instruction
                  ? jsxs('div', {
                      style: { display: 'flex', flexDirection: 'column', gap: 6 },
                      children: [
                        jsx('div', { className: 'ke-sub', children: t('ui.handoff.sent', { reason: item.route_text || '' }) }),
                        jsx(Textarea, { rows: 6, readOnly: true, value: result.instruction }),
                        jsx('div', {
                          style: { display: 'flex', justifyContent: 'flex-end' },
                          children: jsx(Button, {
                            size: 'sm',
                            variant: 'ghost',
                            onClick: copyInstruction,
                            children: copied ? t('ui.handoff.copied') : t('ui.handoff.copy')
                          })
                        })
                      ]
                    })
                  : null
              ]
            })
          : null,
        item.conditions ? jsx(Conditions, { list: item.conditions, t }) : null,
        item.comments ? jsx(Comments, { list: item.comments, t }) : null
      ]
    })
  }

  return jsxs(Fragment, {
    children: [
      jsx('div', { className: 'ke-backdrop', onClick: onClose }),
      jsxs('aside', {
        className: 'ke-drawer',
        ref: drawerRef,
        tabIndex: -1,
        onKeyDown: onDrawerKeyDown,
        role: 'dialog',
        'aria-modal': true,
        'aria-label': (item && item.title) || target.task_id,
        children: [
          jsxs('div', {
            className: 'ke-drawer-head',
            children: [
              jsxs('div', {
                style: { minWidth: 0 },
                children: [
                  jsx('div', { className: 'ke-label', children: t('ui.drawer.project') }),
                  jsxs('div', {
                    className: 'ke-cell-main',
                    children: [
                      jsx('span', { style: { fontWeight: 600 }, children: (item && item.board_name) || target.board }),
                      jsx(StatusTag, { status: item && item.board_status, t })
                    ]
                  }),
                  item && item.title
                    ? jsx('div', { className: 'ke-label', style: { marginTop: 8 }, children: t('ui.drawer.card') })
                    : null,
                  item && item.title
                    ? jsx('div', { className: 'ke-muted', style: { marginTop: 2, overflowWrap: 'anywhere' }, children: item.title })
                    : null
                ]
              }),
              jsx(Button, {
                variant: 'ghost',
                size: 'icon-xs',
                'aria-label': t('ui.drawer.close'),
                title: t('ui.drawer.close'),
                onClick: onClose,
                children: jsx(Codicon, { name: 'close' })
              })
            ]
          }),
          jsx('div', { className: 'ke-drawer-body', children: body })
        ]
      })
    ]
  })
}

// -- the page -----------------------------------------------------------------------------------
function BoardFilter({ boards, names, statuses, value, onChange, t, allLabel }) {
  return jsx(Select, {
    value,
    onValueChange: onChange,
    children: [
      jsx(SelectTrigger, { style: { minWidth: 170 }, 'aria-label': allLabel || t('ui.filter.all'), children: jsx(SelectValue, {}) }, 'trigger'),
      jsx(
        SelectContent,
        {
          children: [
            jsx(SelectItem, { value: 'all', children: allLabel || t('ui.filter.all') }, 'all'),
            ...boards.map(b =>
              jsx(
                SelectItem,
                {
                  value: b,
                  children:
                    ((names && names[b]) || b) +
                    (statuses && isPaused(statuses[b]) ? ' · ' + t('ui.status.' + statuses[b]) : '')
                },
                b
              )
            )
          ]
        },
        'content'
      )
    ]
  })
}

// -- project map ---------------------------------------------------------------------------------
// One board's cards as a flow (GET /graph): lanes by agent, columns by dependency level ("By profile")
// or by period ("Timeline"). The server decides everything; this only turns lanes and columns into
// pixels. Pan and zoom write the transform directly, so they never re-render the cards.
const MAP = {
  H: 520,
  CARD_W: 200,
  CARD_H: 64,
  COL_W: 240,
  ROW_H: 76,
  LANE_W: 110,
  HEAD_H: 44,
  LANE_PAD: 10,
  END_W: 150,
  Z_MIN: 0.15,
  Z_MAX: 1.5,
  Z_START: 0.6,
  DRAG_PX: 4
}
const MAP_STATUSES = ['todo', 'ready', 'running', 'review', 'blocked', 'triage', 'done']
const MAP_MODES = ['profile', 'timeline']

function mapStatus(t, status) {
  return MAP_STATUSES.includes(status) ? t('ui.map.status.' + status) : String(status || '')
}

function mapTone(node) {
  if (node.needs_you) return 'var(--ui-yellow)'
  if (node.status === 'running' || node.status === 'review') return 'var(--ui-green)'
  if (node.status === 'blocked' || node.status === 'triage') return 'var(--ui-red)'
  return 'var(--ui-stroke-secondary)'
}

function clampZoom(z) {
  return Math.min(MAP.Z_MAX, Math.max(MAP.Z_MIN, z))
}

function mapCurve(a, b) {
  if (a.x === b.x) {
    const x = a.x + MAP.CARD_W / 2
    const down = b.y > a.y
    return 'M' + x + ' ' + (down ? a.y + MAP.CARD_H : a.y) + ' L' + x + ' ' + (down ? b.y : b.y + MAP.CARD_H)
  }
  const x1 = a.x + MAP.CARD_W
  const y1 = a.y + MAP.CARD_H / 2
  const x2 = b.x
  const y2 = b.y + MAP.CARD_H / 2
  const m = Math.max(30, Math.abs(x2 - x1) / 2)
  return 'M' + x1 + ' ' + y1 + ' C' + (x1 + m) + ' ' + y1 + ', ' + (x2 - m) + ' ' + y2 + ', ' + x2 + ' ' + y2
}

function mapBox(points) {
  if (!points.length) return null
  return {
    x0: Math.min(...points.map(p => p.x)),
    y0: Math.min(...points.map(p => p.y)),
    x1: Math.max(...points.map(p => p.x)) + MAP.CARD_W,
    y1: Math.max(...points.map(p => p.y)) + MAP.CARD_H
  }
}

// Positions of every card, link, lane and column header for one mode.
function mapLayout(data, mode) {
  const nodes = data.nodes || []
  const timeline = mode === 'timeline'
  const keys = timeline ? (data.buckets || []).map(b => b.key).concat(['now', 'next']) : []
  const colOf = n => (timeline ? Math.max(0, keys.indexOf(n.bucket)) : n.level || 0)
  const cols = timeline ? keys.length : nodes.reduce((m, n) => Math.max(m, (n.level || 0) + 1), 1)
  const lanes = (data.profiles || []).slice()
  nodes.forEach(n => {
    if (!lanes.includes(n.assignee || '')) lanes.push(n.assignee || '')
  })
  const cellKey = (lane, col) => lane + '\u0000' + col
  const cells = {}
  nodes.forEach(n => {
    const k = cellKey(n.assignee || '', colOf(n))
    ;(cells[k] = cells[k] || []).push(n)
  })
  const byCreated = (a, b) => (a.created_at || 0) - (b.created_at || 0)
  const order = timeline ? (a, b) => (a.level || 0) - (b.level || 0) || byCreated(a, b) : byCreated
  Object.values(cells).forEach(list => list.sort(order))

  const top = timeline ? MAP.HEAD_H : MAP.LANE_PAD
  const pos = {}
  const laneRows = []
  let y = top
  lanes.forEach(name => {
    let rows = 1
    for (let c = 0; c < cols; c++) rows = Math.max(rows, (cells[cellKey(name, c)] || []).length)
    const h = rows * MAP.ROW_H + 2 * MAP.LANE_PAD
    for (let c = 0; c < cols; c++) {
      ;(cells[cellKey(name, c)] || []).forEach((n, i) => {
        pos[n.id] = { x: MAP.LANE_W + c * MAP.COL_W, y: y + MAP.LANE_PAD + i * MAP.ROW_H }
      })
    }
    laneRows.push({ name, y, h })
    y += h
  })

  const endX = MAP.LANE_W + cols * MAP.COL_W
  const width = endX + MAP.END_W + 40
  const height = y + MAP.LANE_PAD
  const labels = {}
  ;(data.buckets || []).forEach(b => {
    labels[b.key] = b.label
  })
  return {
    cards: nodes.map(n => ({ node: n, x: pos[n.id].x, y: pos[n.id].y })),
    edges: (data.edges || [])
      .filter(e => pos[e.from] && pos[e.to])
      .map(e => ({ from: e.from, to: e.to, d: mapCurve(pos[e.from], pos[e.to]) })),
    lanes: laneRows,
    heads: keys.map((key, c) => ({ key, label: labels[key] || '', x: MAP.LANE_W + c * MAP.COL_W })),
    top,
    endX,
    width,
    height,
    openBox: mapBox(nodes.filter(n => n.status !== 'done').map(n => pos[n.id])),
    endBox: { x0: Math.max(0, endX - MAP.COL_W), y0: top, x1: endX + MAP.END_W, y1: Math.max(height, top + MAP.CARD_H) },
    allBox: { x0: 0, y0: 0, x1: width, y1: height }
  }
}

function useInView(ref) {
  const [seen, setSeen] = useState(false)

  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setSeen(true)
      return undefined
    }
    const io = new IntersectionObserver(entries => setSeen(entries.some(e => e.isIntersecting)))
    io.observe(el)
    return () => io.disconnect()
  }, [ref])

  return seen
}

function useGraph(board, active) {
  return useQuery({
    queryKey: [ID, 'graph', board],
    queryFn: () => api('/graph?board=' + encodeURIComponent(board)),
    enabled: !!board,
    refetchInterval: active ? POLL_MS : false,
    staleTime: POLL_MS / 2,
    retry: 1
  })
}

function mapTag(t, n) {
  const cuts = [
    n.before > 0 ? t('ui.map.before', { n: n.before }) : null,
    n.after > 0 ? t('ui.map.after', { n: n.after }) : null
  ].filter(Boolean)
  if (n.needs_you) return { tag: t('ui.section.needs_you'), extra: cuts.join(' · ') }
  return { tag: cuts.length ? cuts.join(' · ') : n.assignee || t('ui.map.no_agent'), extra: '' }
}

const MapCards = memo(function MapCards({ layout, hot, related, t, onPick, onHot }) {
  const card = ({ node: n, x, y }) => {
    const { tag, extra } = mapTag(t, n)
    const moving = n.status === 'running' || n.status === 'review'
    const cls = ['ke-map-card', n.status === 'done' ? 'ke-map-done' : '', n.needs_you ? 'ke-map-you' : '',
      hot && !related.has(n.id) ? 'ke-map-dim' : ''].filter(Boolean).join(' ')
    return jsxs(
      'button',
      {
        type: 'button',
        className: cls,
        style: { left: x, top: y, '--ke-tone': mapTone(n) },
        title: extra ? n.title + ' (' + extra + ')' : n.title,
        'aria-label': [n.title, mapStatus(t, n.status), n.assignee || t('ui.map.no_agent')].join(', '),
        onClick: () => onPick(n),
        onMouseEnter: () => onHot(n.id),
        onMouseLeave: () => onHot(null),
        onFocus: () => onHot(n.id),
        onBlur: () => onHot(null),
        children: [
          jsx('span', { className: 'ke-map-title', children: n.title }),
          jsxs('span', {
            className: 'ke-map-meta',
            children: [
              jsxs('span', { children: [moving ? jsx('i', { className: 'ke-map-pulse' }) : null, mapStatus(t, n.status)] }),
              jsx('span', { children: tag })
            ]
          })
        ]
      },
      n.id
    )
  }

  return jsxs(Fragment, {
    children: [
      ...layout.lanes.map(l =>
        jsxs(
          Fragment,
          {
            children: [
              jsx('div', { className: 'ke-map-lane', style: { top: l.y, height: l.h, width: layout.width } }),
              jsx('div', {
                className: 'ke-map-lane-name',
                style: { top: l.y + l.h / 2 - 9 },
                title: l.name || t('ui.map.no_agent'),
                children: l.name || t('ui.map.no_agent')
              })
            ]
          },
          'lane-' + l.name
        )
      ),
      ...layout.heads.map(h =>
        jsx(
          'div',
          {
            className: 'ke-map-head',
            style: { left: h.x },
            children: h.key === 'now' ? t('ui.map.now') : h.key === 'next' ? t('ui.map.next') : h.label
          },
          'head-' + h.key
        )
      ),
      jsx(
        'div',
        {
          className: 'ke-map-end',
          style: { left: layout.endX, top: layout.top, height: Math.max(MAP.CARD_H, layout.height - layout.top - MAP.LANE_PAD) },
          children: t('ui.map.end_known')
        },
        'end'
      ),
      jsx(
        'svg',
        {
          className: 'ke-map-svg',
          width: layout.width,
          height: layout.height,
          'aria-hidden': true,
          children: layout.edges.map(e => {
            const on = hot && (e.from === hot || e.to === hot)
            return jsx('path', { d: e.d, className: on ? 'ke-hot' : hot ? 'ke-map-dim' : undefined }, e.from + '>' + e.to)
          })
        },
        'links'
      ),
      ...layout.cards.map(card)
    ]
  })
})

function MapCardPanel({ board, taskId, t, onPick, onClose }) {
  const q = useQuery({
    queryKey: [ID, 'card', board, taskId],
    queryFn: () => api('/card?board=' + encodeURIComponent(board) + '&task_id=' + encodeURIComponent(taskId)),
    retry: false
  })
  const d = q.data
  const when = s => (s ? new Date(s * 1000).toLocaleString() : '')
  const links = (label, list) =>
    list && list.length
      ? [
          jsx('div', { className: 'ke-label', children: label }, label),
          ...list.map(c =>
            jsx('button', { type: 'button', className: 'ke-map-link', onClick: () => onPick(c.id), children: c.short }, label + c.id)
          )
        ]
      : []
  let body
  if (q.isError) {
    body = [jsx('div', { className: 'ke-muted', children: t('ui.map.panel.gone') }, 'gone')]
  } else if (!d) {
    body = [jsx('div', { className: 'ke-muted', children: t('ui.loading') }, 'loading')]
  } else {
    body = [
      jsx('div', { className: 'ke-map-panel-title', children: d.title }, 'title'),
      jsx('div', { className: 'ke-sub', children: [mapStatus(t, d.status), d.assignee || t('ui.map.no_agent')].join(' · ') }, 'sub'),
      d.created_at ? jsx('div', { className: 'ke-sub', children: t('ui.map.panel.created') + ': ' + when(d.created_at) }, 'created') : null,
      d.completed_at
        ? jsx('div', { className: 'ke-sub', children: t('ui.map.panel.completed') + ': ' + when(d.completed_at) }, 'completed')
        : null,
      d.summary ? jsx('div', { children: d.summary }, 'summary') : null,
      ...links(t('ui.map.panel.depends'), d.parents),
      ...links(t('ui.map.panel.releases'), d.children)
    ]
  }

  return jsxs('div', {
    className: 'ke-map-panel',
    role: 'dialog',
    'aria-label': d ? d.title : t('ui.map.title'),
    children: [
      jsx(
        'div',
        {
          style: { display: 'flex', justifyContent: 'flex-end' },
          children: jsx(Button, {
            variant: 'ghost',
            size: 'icon-xs',
            title: t('ui.map.panel.close'),
            'aria-label': t('ui.map.panel.close'),
            onClick: onClose,
            children: jsx(Codicon, { name: 'close' })
          })
        },
        'close'
      ),
      ...body
    ]
  })
}

// The next cards of one board (GET /upcoming): a single lane, in Hermes' dispatch order, the server's forecast.
function useUpcoming(board, active) {
  return useQuery({
    queryKey: [ID, 'upcoming', board],
    queryFn: () => api('/upcoming?board=' + encodeURIComponent(board)),
    enabled: !!board,
    refetchInterval: active ? POLL_MS : false,
    staleTime: POLL_MS / 2,
    retry: 1
  })
}

function upNextReason(t, e) {
  if (e.reason === 'after') return t('ui.next.reason.after', { title: e.after })
  return e.reason === 'review' ? t('ui.next.reason.review') : t('ui.next.reason.ready')
}

function UpNext({ boards, names, statuses, filter, t }) {
  const [board, setBoardState] = useState(() => storageGet('next_board', '') || (filter && filter !== 'all' ? filter : ''))
  const [panel, setPanel] = useState(null)
  const sectionRef = useRef(null)
  const visible = useInView(sectionRef)
  const known = !board || (boards || []).includes(board)

  useEffect(() => {
    if (!known) {
      setBoardState('')
      storageSet('next_board', '')
    }
  }, [known])

  const q = useUpcoming(known ? board : '', visible)
  const data = q.data && q.data.board === board ? q.data : null
  const setBoard = value => {
    const next = value === 'all' ? '' : value
    setBoardState(next)
    storageSet('next_board', next)
    setPanel(null)
  }

  const bar = jsx(BoardFilter, {
    boards: boards || [],
    names,
    statuses,
    value: board || 'all',
    allLabel: t('ui.map.select'),
    onChange: setBoard,
    t
  })

  let body
  if (!board) {
    body = jsx('div', { className: 'ke-next-invite', children: t('ui.next.invite') })
  } else if (!data && q.isError) {
    body = jsx('div', { className: 'ke-next-invite', children: t('ui.offline') })
  } else if (!data) {
    body = jsx('div', { className: 'ke-next-invite', children: t('ui.loading') })
  } else {
    const running = data.running || []
    const steps = []
    ;(data.next || []).forEach((e, i) => {
      steps.push(jsx('span', { className: 'ke-next-arrow', 'aria-hidden': 'true', children: '↓' }, 'a' + e.id))
      steps.push(
        jsxs(
          'button',
          {
            type: 'button',
            className: 'ke-next-card',
            title: e.title,
            onClick: () => setPanel(e.id),
            children: [
              jsx('span', { className: 'ke-next-num', children: String(i + 1) }),
              jsxs('span', {
                className: 'ke-next-body',
                children: [
                  jsx('span', { className: 'ke-next-title', children: e.title }),
                  jsx('span', {
                    className: 'ke-next-meta',
                    children: (e.assignee || t('ui.map.no_agent')) + ' · ' + upNextReason(t, e)
                  })
                ]
              })
            ]
          },
          e.id
        )
      )
    })
    const tail = [
      data.more > 0 ? t('ui.next.more', { n: data.more }) : null,
      data.behind_blocked > 0 ? t('ui.next.behind', { n: data.behind_blocked }) : null
    ].filter(Boolean)
    body = jsxs('div', {
      className: 'ke-next',
      children: [
        jsxs('div', {
          className: 'ke-next-lane',
          children: [
            jsx('div', {
              className: 'ke-next-now',
              title: running.map(r => r.title).join('\n'),
              children: running.length ? t('ui.next.now', { n: running.length }) : t('ui.next.idle')
            }),
            ...steps,
            steps.length ? null : jsx('div', { className: 'ke-next-empty', children: t('ui.next.empty') }),
            tail.length
              ? jsx('div', { className: 'ke-next-tail', title: (data.blockers || []).join('\n'), children: tail.join(' · ') })
              : null
          ]
        }),
        jsx('div', { className: 'ke-next-note', children: t('ui.next.forecast') }),
        panel ? jsx(MapCardPanel, { board, taskId: panel, t, onPick: setPanel, onClose: () => setPanel(null) }, panel) : null
      ]
    })
  }

  return jsx('div', { ref: sectionRef, children: jsx(Section, { title: t('ui.next.title'), extra: bar, children: body }) })
}

function ProjectMap({ boards, names, statuses, filter, t, onOpen }) {
  const [board, setBoardState] = useState('') // folded on load: nothing is drawn until a project is picked
  const [open, setOpen] = useState(false)
  const [mode, setModeState] = useState(() => (storageGet('map_mode', 'profile') === 'timeline' ? 'timeline' : 'profile'))
  const [hot, setHot] = useState(null)
  const [panel, setPanel] = useState(null)
  const [vpEl, setVpEl] = useState(null) // the viewport, once drawn (an empty board has a layout but none)
  const sectionRef = useRef(null)
  const vpRef = useRef(null)
  const worldRef = useRef(null)
  const pctRef = useRef(null)
  const view = useRef({ x: 0, y: 0, z: 1 })
  const drag = useRef(null)
  const moved = useRef(false)
  const framed = useRef('')
  const visible = useInView(sectionRef)
  const known = !board || (boards || []).includes(board)

  useEffect(() => {
    if (!known) {
      setBoardState('')
      storageSet('map_board', '')
    }
  }, [known])

  const graph = useGraph(known && open ? board : '', visible)
  const data = graph.data && graph.data.board === board ? graph.data : null
  const sig = data ? JSON.stringify([data.nodes, data.edges, data.buckets, data.profiles]) : ''
  const layout = useMemo(() => (data ? mapLayout(data, mode) : null), [sig, mode]) // eslint-disable-line react-hooks/exhaustive-deps

  const related = useMemo(() => {
    const out = new Set(hot ? [hot] : [])
    if (hot && layout) {
      layout.edges.forEach(e => {
        if (e.from === hot) out.add(e.to)
        if (e.to === hot) out.add(e.from)
      })
    }
    return out
  }, [hot, layout])

  const applyView = useCallback(() => {
    const v = view.current
    if (worldRef.current) worldRef.current.style.transform = 'translate(' + v.x + 'px, ' + v.y + 'px) scale(' + v.z + ')'
    if (pctRef.current) pctRef.current.textContent = Math.round(v.z * 100) + '%'
  }, [])

  const setViewport = useCallback(el => {
    vpRef.current = el
    setVpEl(el)
  }, [])

  const frameBox = useCallback(
    (box, minZoom) => {
      const el = vpRef.current
      if (!el || !box) return false
      const w = el.clientWidth || 800
      const fit = Math.min(w / (box.x1 - box.x0 + 60), MAP.H / (box.y1 - box.y0 + 60))
      const z = clampZoom(minZoom === undefined ? fit : Math.max(minZoom, Math.min(1, fit)))
      view.current = { z, x: w / 2 - ((box.x0 + box.x1) / 2) * z, y: MAP.H / 2 - ((box.y0 + box.y1) / 2) * z }
      applyView()
      return true
    },
    [applyView]
  )

  const zoomAt = useCallback(
    (factor, cx, cy) => {
      const v = view.current
      const z = clampZoom(v.z * factor)
      view.current = { z, x: cx - ((cx - v.x) * z) / v.z, y: cy - ((cy - v.y) * z) / v.z }
      applyView()
    },
    [applyView]
  )

  // frame once per project and mode; a refresh keeps the user's position
  useEffect(() => {
    if (!layout) return
    const key = board + '/' + mode
    if (framed.current !== key && frameBox(layout.openBox || layout.endBox, MAP.Z_START)) {
      framed.current = key
    } else {
      applyView()
    }
  }, [layout, board, mode, vpEl, frameBox, applyView])

  // Ctrl + wheel zooms; the wheel alone keeps scrolling the page
  useEffect(() => {
    const el = vpEl
    if (!el) return undefined
    const onWheel = e => {
      if (!e.ctrlKey) return
      e.preventDefault()
      const r = el.getBoundingClientRect()
      zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX - r.left, e.clientY - r.top)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [vpEl, zoomAt])

  const setBoard = value => {
    const next = value === 'all' ? '' : value
    setBoardState(next)
    setOpen(true)
    setPanel(null)
    setHot(null)
  }
  const setMode = value => {
    setModeState(value)
    storageSet('map_mode', value)
    setPanel(null)
  }
  const pick = n => {
    if (moved.current) return
    if (n.needs_you) {
      onOpen({ board, task_id: n.id }, null)
    } else {
      setPanel(n.id)
    }
  }
  const onPointerDown = e => {
    if (e.button !== 0 || (e.target.closest && e.target.closest('.ke-map-zoom, .ke-map-panel'))) return
    drag.current = { x: e.clientX, y: e.clientY, vx: view.current.x, vy: view.current.y, id: e.pointerId }
    moved.current = false
  }
  const onPointerMove = e => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    if (!moved.current && Math.hypot(dx, dy) > MAP.DRAG_PX) {
      moved.current = true
      try {
        vpRef.current.setPointerCapture(d.id)
      } catch (err) {
        // a pointer that already ended cannot be captured; the drag still works without it
      }
      vpRef.current.classList.add('ke-dragging')
    }
    if (moved.current) {
      view.current = { ...view.current, x: d.vx + dx, y: d.vy + dy }
      applyView()
    }
  }
  const onPointerUp = () => {
    drag.current = null
    if (vpRef.current) vpRef.current.classList.remove('ke-dragging')
  }

  const bar = jsxs('span', {
    className: 'ke-map-bar',
    children: [
      jsx(BoardFilter, {
        boards: boards || [],
        names,
        statuses,
        value: board || 'all',
        allLabel: t('ui.map.select'),
        onChange: setBoard,
        t
      }),
      ...MAP_MODES.map(m =>
        jsx(
          'button',
          { type: 'button', className: 'ke-chip-btn', 'aria-pressed': mode === m, onClick: () => setMode(m), children: t('ui.map.mode.' + m) },
          m
        )
      ),
      jsx(Button, {
        variant: 'ghost',
        size: 'xs',
        'aria-expanded': open,
        title: t(open ? 'ui.map.fold' : 'ui.map.unfold'),
        'aria-label': t(open ? 'ui.map.fold' : 'ui.map.unfold'),
        onClick: () => setOpen(!open),
        children: jsx(Codicon, { name: open ? 'chevron-up' : 'chevron-down' })
      })
    ]
  })

  let body
  if (!board) {
    body = jsx('div', { className: 'ke-map-invite', children: t('ui.map.invite') })
  } else if (!data && graph.isError) {
    body = jsx('div', { className: 'ke-map-invite', children: t('ui.offline') })
  } else if (!data) {
    body = jsx('div', { className: 'ke-map-invite', children: t('ui.loading') })
  } else if (!data.total) {
    body = jsx('div', { className: 'ke-map-invite', children: t('ui.map.empty') })
  } else {
    const notes = [
      data.total > data.shown ? t('ui.map.showing', { shown: data.shown, total: data.total }) : null,
      graph.isError ? t('ui.offline') : null
    ].filter(Boolean)
    body = jsxs('div', {
      ref: setViewport,
      className: 'ke-map-vp',
      onPointerDown,
      onPointerMove,
      onPointerUp,
      onPointerCancel: onPointerUp,
      children: [
        jsx('div', {
          ref: worldRef,
          className: 'ke-map-world',
          style: { width: layout.width, height: layout.height },
          children: jsx(MapCards, { layout, hot, related, t, onPick: pick, onHot: setHot })
        }),
        notes.length ? jsx('div', { className: 'ke-map-note', children: notes.join(' · ') }) : null,
        jsxs('div', {
          className: 'ke-map-zoom',
          children: [
            jsx(Button, {
              variant: 'ghost',
              size: 'xs',
              title: t('ui.map.zoom_out'),
              'aria-label': t('ui.map.zoom_out'),
              onClick: () => zoomAt(1 / 1.2, (vpRef.current.clientWidth || 800) / 2, MAP.H / 2),
              children: '−'
            }),
            jsx('span', { ref: pctRef, className: 'ke-map-pct' }),
            jsx(Button, {
              variant: 'ghost',
              size: 'xs',
              title: t('ui.map.zoom_in'),
              'aria-label': t('ui.map.zoom_in'),
              onClick: () => zoomAt(1.2, (vpRef.current.clientWidth || 800) / 2, MAP.H / 2),
              children: '+'
            }),
            jsx(Button, { variant: 'ghost', size: 'xs', onClick: () => frameBox(layout.allBox), children: t('ui.map.zoom_fit') })
          ]
        }),
        panel
          ? jsx(
              MapCardPanel,
              { board, taskId: panel, t, onPick: setPanel, onClose: () => setPanel(null) },
              panel
            )
          : null
      ]
    })
  }

  return jsx('div', {
    ref: sectionRef,
    children: jsx(Section, { title: t('ui.map.title'), extra: bar, closed: !open, children: body })
  })
}

function EmpoweredPage() {
  const infraRef = useRef(null)
  const t = useStrings()
  const version = useVersion()
  const now = useClock()
  const [board, setBoardState] = useState(() => storageGet('board', 'all'))
  const [open, setOpen] = useState(null)
  const [projectsOpen, setProjectsOpen] = useState(false)
  const [chain, setChain] = useState(null)
  const [tab, setTabState] = useState(() => (storageGet('tab', 'main') === 'flow' ? 'flow' : 'main'))
  const overview = useOverview(board, POLL_MS)
  const data = overview.data

  const setBoard = value => {
    setBoardState(value)
    storageSet('board', value)
  }

  const setTab = value => {
    setTabState(value)
    storageSet('tab', value)
  }

  useEffect(() => {
    // a remembered board that no longer exists falls back to every board
    if (board !== 'all' && overview.error && backendMissing(overview.error) && data === undefined) {
      setBoard('all')
    }
  }, [overview.error])

  const onOpen = (item, option) => setOpen({ board: item.board, task_id: item.task_id, option })
  const onClose = useCallback(() => setOpen(null), [])
  const nowS = Math.floor(now / 1000)
  const live = !overview.error && data
  const updated = overview.dataUpdatedAt ? Math.max(0, Math.floor((now - overview.dataUpdatedAt) / 1000)) : null
  const boardsStatus = (data && data.boards_status) || []
  const statusOf = {}
  boardsStatus.forEach(row => {
    statusOf[row.board] = row.status
  })

  const header = jsxs('div', {
    className: 'ke-header',
    children: [
      jsxs('div', {
        className: 'ke-brand',
        children: [
          jsx('span', { className: 'ke-brand-name', children: BRAND }),
          jsx('span', { className: 'ke-faint', children: '·' }),
          jsx('span', { className: 'ke-brand-sub', children: t('ui.subtitle') }),
          version ? jsx('span', { className: 'ke-faint', title: t('ui.version'), children: 'v' + version }) : null
        ]
      }),
      jsxs('div', {
        className: 'ke-tools',
        children: [
          data
            ? jsx(BoardFilter, { boards: data.boards || [], names: data.board_names, statuses: statusOf, value: board, onChange: setBoard, t })
            : null,
          data
            ? jsx(Button, {
                variant: 'ghost',
                size: 'xs',
                'aria-pressed': projectsOpen,
                title: t('ui.projects.title'),
                onClick: () => setProjectsOpen(!projectsOpen),
                children: jsxs('span', {
                  className: 'ke-head-toggle',
                  children: [jsx(Codicon, { name: 'project' }), jsx('span', { children: t('ui.projects') })]
                })
              })
            : null,
          jsxs('span', {
            className: 'ke-live',
            children: [
              jsx('span', { className: live ? 'ke-dot ke-dot-green' : 'ke-dot ke-dot-red' }),
              jsx('span', { children: live ? t('ui.live') : t('ui.offline') }),
              live && updated !== null ? jsx('span', { className: 'ke-faint', children: t('ui.updated', { age: ageText(t, updated) }) }) : null
            ]
          }),
          jsx(Button, {
            variant: 'ghost',
            size: 'icon-xs',
            title: t('ui.settings'),
            'aria-label': t('ui.settings'),
            onClick: () => host.navigate(SETTINGS_ROUTE),
            children: jsx(Codicon, { name: 'gear' })
          })
        ]
      })
    ]
  })

  let content

  if (!data && overview.isLoading) {
    content = jsx('div', { className: 'ke-muted', children: t('ui.loading') })
  } else if (!data) {
    content = jsx('div', {
      className: 'ke-error',
      children: jsx(ErrorState, {
        title: t('ui.error.title'),
        description: backendMissing(overview.error)
          ? t('ui.error.backend')
          : String((overview.error && overview.error.message) || overview.error || ''),
        children: jsx('div', {
          style: { display: 'flex', justifyContent: 'center' },
          children: jsx(Button, { size: 'sm', onClick: () => overview.refetch(), children: t('ui.error.retry') })
        })
      })
    })
  } else {
    const m = data.metrics || {}
    const tabs = jsx('div', {
      className: 'ke-tabs',
      role: 'tablist',
      children: [
        ['main', t('ui.tab.main')],
        ['flow', t('ui.tab.flow')]
      ].map(([key, label]) =>
        jsx('button', { type: 'button', role: 'tab', className: 'ke-tab', 'aria-selected': tab === key, onClick: () => setTab(key), children: label }, key)
      )
    })
    content = tab === 'flow'
      ? jsxs(Fragment, {
          children: [
            projectsOpen ? jsx(Projects, { boards: boardsStatus, t, onClose: () => setProjectsOpen(false) }) : null,
            tabs,
            jsx(FlowTab, { board, t })
          ]
        })
      : jsxs(Fragment, {
      children: [
        projectsOpen ? jsx(Projects, { boards: boardsStatus, t, onClose: () => setProjectsOpen(false) }) : null,
        tabs,
        jsxs('div', {
          className: 'ke-metrics',
          children: [
            jsx(Metric, { label: t('ui.metric.needs_you'), value: m.needs_you, tone: 'amber' }),
            jsx(Metric, { label: t('ui.metric.impacted'), value: m.impacted_cards, tone: 'amber' }),
            jsx(Metric, { label: t('ui.metric.workers'), value: m.workers_running, tone: 'green' }),
            jsx(Metric, {
              label: t('ui.metric.incidents'),
              value: m.incidents,
              tone: m.incidents ? 'red' : 'neutral',
              onClick: m.incidents
                ? () => {
                    if (infraRef.current) infraRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  }
                : undefined
            })
          ]
        }),
        jsx(ProjectMap, { boards: data.boards || [], names: data.board_names, statuses: statusOf, filter: board, t, onOpen }),
        jsxs('div', {
          className: 'ke-cols',
          children: [
            jsxs('div', {
              className: 'ke-col',
              children: [
                jsx(NeedsYou, { items: data.needs_you || [], t, onOpen, onExplain: setChain }),
                jsx(Handoffs, { items: data.handoffs || [], t, onOpen }),
                jsx(SuspendedProjects, { items: data.suspended || [], t, onOpen, onExplain: setChain })
              ]
            }),
            jsxs('div', {
              className: 'ke-col',
              children: [
                jsx(Running, { rows: data.running || [], t }),
                jsx(UpNext, { boards: data.boards || [], names: data.board_names, statuses: statusOf, filter: board, t }),
                chain
                  ? jsx(BlockChain, { target: chain, t, onClose: () => setChain(null) }, chain.board + '/' + chain.task_id)
                  : jsx(Timeline, { entries: data.timeline || [], t, nowS }),
                jsx('div', { ref: infraRef, children: jsx(Infra, { infra: data.infra, t }) })
              ]
            })
          ]
        })
      ]
    })
  }

  return jsxs('div', {
    className: 'ke-root',
    children: [
      jsx('style', { children: CSS }),
      jsx('div', { className: 'ke-scroll', children: jsxs('div', { className: 'ke-wrap', children: [header, content] }) }),
      open ? jsx(Drawer, { target: open, t, onClose }, open.board + '/' + open.task_id + '/' + (open.option || '')) : null
    ]
  })
}

// -- indicators tab ------------------------------------------------------------------------------
const FLOW_DAYS = [7, 30]
const STATE_COLOR = {
  queue: 'var(--ui-text-tertiary)',
  running: 'var(--ui-green)',
  human: 'var(--ui-yellow)',
  dep: 'var(--ui-purple)',
  guard: 'var(--ui-red)',
  failure: 'color-mix(in srgb, var(--ui-red) 55%, var(--ui-text-tertiary))'
}
const FAILURE_COLOR = {
  infra: 'var(--ui-red)',
  content: 'color-mix(in srgb, var(--ui-red) 55%, var(--ui-text-tertiary))',
  quota: 'var(--ui-yellow)',
  rework: 'var(--ui-purple)'
}
const AGE_COLOR = ['var(--ui-green)', 'var(--ui-text-tertiary)', 'var(--ui-yellow)', 'var(--ui-red)',
  'color-mix(in srgb, var(--ui-red) 55%, var(--ui-text-tertiary))']

function useFlow(board, days, enabled) {
  const q = (board && board !== 'all' ? '&board=' + encodeURIComponent(board) : '')
  return useQuery({
    queryKey: [ID, 'flow', board || 'all', days],
    queryFn: () => api('/flow?days=' + days + q),
    enabled,
    refetchInterval: 60000,
    staleTime: 30000,
    retry: 1
  })
}

function Legend({ keys, colors, label }) {
  return jsx('div', {
    className: 'ke-legend',
    children: keys.map(k =>
      jsxs('span', { children: [jsx('i', { className: 'ke-swatch', style: { background: colors[k] } }), label(k)] }, k)
    )
  })
}

function StackBar({ parts, colors, total, title }) {
  const sum = total || Object.values(parts).reduce((a, b) => a + b, 0)
  return jsx('div', {
    className: 'ke-hbar',
    title,
    children: sum
      ? Object.keys(parts)
          .filter(k => parts[k] > 0)
          .map(k => jsx('span', { style: { width: (100 * parts[k]) / sum + '%', background: colors[k] } }, k))
      : null
  })
}

function TimeChart({ rows, states, stalled, t }) {
  const hours = s => Math.round(s / 360) / 10
  return jsx(Section, {
    title: t('ui.flow.time.title'),
    children: jsxs(Fragment, {
      children: [
        jsx('div', { className: 'ke-muted', children: t('ui.flow.time.help') }),
        ...rows.map(r =>
          jsxs(
            'div',
            {
              className: 'ke-hbar-row',
              children: [
                jsx('span', { className: 'ke-ellipsis', title: r.board_title, children: r.board_title }),
                jsx(StackBar, {
                  parts: r.seconds,
                  colors: STATE_COLOR,
                  title: states.map(s => t('ui.flow.state.' + s) + ': ' + hours(r.seconds[s]) + ' h').join(' · ')
                }),
                jsx('span', { className: 'ke-muted', children: '' })
              ]
            },
            r.board
          )
        ),
        jsx(Legend, { keys: states, colors: STATE_COLOR, label: k => t('ui.flow.state.' + k) }),
        stalled && stalled.summed_s > 0
          ? jsx('div', {
              className: 'ke-muted',
              children: t('ui.flow.time.wall', { wall: ageText(t, stalled.wall_s), summed: ageText(t, stalled.summed_s) })
            })
          : null
      ]
    })
  })
}

function QueueChart({ rows, t }) {
  const max = Math.max(1, ...rows.map(r => r.count))
  return jsx(Section, {
    title: t('ui.flow.queue.title'),
    children: jsxs(Fragment, {
      children: [
        jsx('div', { className: 'ke-muted', children: t('ui.flow.queue.help') }),
        rows.length
          ? rows.map(r =>
              jsxs(
                'div',
                {
                  className: 'ke-hbar-row',
                  children: [
                    jsx('span', { className: 'ke-ellipsis', children: r.profile }),
                    jsx(StackBar, { parts: { queue: r.count }, colors: STATE_COLOR, total: max }),
                    jsx('span', { className: 'ke-muted', children: t('ui.flow.queue.row', { n: r.count, age: ageText(t, r.avg_wait_s) }) })
                  ]
                },
                r.profile
              )
            )
          : jsx(Empty, { text: t('ui.flow.queue.empty') })
      ]
    })
  })
}

function Sparkline({ values }) {
  const pts = values.map((v, i) => [i, v]).filter(p => p[1] !== null && p[1] !== undefined)
  if (pts.length < 2) {
    return null
  }
  const max = Math.max(...pts.map(p => p[1])) || 1
  const w = 280
  const h = 56
  const step = values.length > 1 ? w / (values.length - 1) : w
  const points = pts.map(p => (p[0] * step).toFixed(1) + ',' + (h - 4 - ((h - 8) * p[1]) / max).toFixed(1)).join(' ')
  return jsx('svg', {
    viewBox: '0 0 ' + w + ' ' + h,
    width: '100%',
    height: h,
    preserveAspectRatio: 'none',
    children: jsx('polyline', { points, fill: 'none', stroke: 'var(--ui-yellow)', strokeWidth: 2, vectorEffect: 'non-scaling-stroke' })
  })
}

function HumanCard({ human, t }) {
  const kpi = (value, label) =>
    jsxs('div', { children: [jsx('div', { className: 'ke-kpi-value', children: value }), jsx('div', { className: 'ke-muted', children: label })] })
  return jsx(Section, {
    title: t('ui.flow.human.title'),
    children: jsxs(Fragment, {
      children: [
        jsx('div', { className: 'ke-muted', children: t('ui.flow.human.help') }),
        jsxs('div', {
          className: 'ke-kpis',
          children: [
            kpi(human.answered ? ageText(t, human.avg_response_s) : '—', t('ui.flow.human.avg')),
            kpi(String(human.reminders_per_wait || 0), t('ui.flow.human.reminders')),
            kpi(String(human.open || 0), t('ui.flow.human.open'))
          ]
        }),
        jsx(Sparkline, { values: human.per_day || [] }),
        jsx('div', { className: 'ke-muted', children: t('ui.flow.human.trend') })
      ]
    })
  })
}

function FailuresChart({ rows, types, t }) {
  const max = Math.max(1, ...rows.map(r => r.total))
  return jsx(Section, {
    title: t('ui.flow.failures.title'),
    children: jsxs(Fragment, {
      children: [
        jsx('div', { className: 'ke-muted', children: t('ui.flow.failures.help') }),
        rows.length
          ? rows.map(r =>
              jsxs(
                'div',
                {
                  className: 'ke-hbar-row',
                  children: [
                    jsx('span', { className: 'ke-ellipsis', children: r.profile }),
                    jsx(StackBar, {
                      parts: r.by_type,
                      colors: FAILURE_COLOR,
                      total: max,
                      title: types.map(k => t('ui.flow.failure.' + k) + ': ' + r.by_type[k]).join(' · ')
                    }),
                    jsx('span', { className: 'ke-muted', children: String(r.total) })
                  ]
                },
                r.profile
              )
            )
          : jsx(Empty, { text: t('ui.flow.failures.empty') }),
        rows.length ? jsx(Legend, { keys: types, colors: FAILURE_COLOR, label: k => t('ui.flow.failure.' + k) }) : null
      ]
    })
  })
}

function AgingChart({ buckets, t }) {
  const max = Math.max(1, ...buckets)
  return jsx(Section, {
    title: t('ui.flow.aging.title'),
    children: jsxs(Fragment, {
      children: [
        jsx('div', { className: 'ke-muted', children: t('ui.flow.aging.help') }),
        jsx('div', {
          className: 'ke-cols-bars',
          children: buckets.map((n, i) =>
            jsxs(
              'div',
              {
                className: 'ke-col-bar',
                children: [
                  jsx('span', { children: String(n) }),
                  jsx('div', { className: 'ke-col-fill', style: { height: (80 * n) / max + '%', background: AGE_COLOR[i] } }),
                  jsx('span', { children: t('ui.flow.aging.' + i) })
                ]
              },
              i
            )
          )
        })
      ]
    })
  })
}

function FlowTab({ board, t }) {
  const [days, setDaysState] = useState(() => Number(storageGet('flow_days', 7)) || 7)
  const flow = useFlow(board, days, true)
  const data = flow.data
  const setDays = d => {
    setDaysState(d)
    storageSet('flow_days', d)
  }
  const bar = jsxs('div', {
    className: 'ke-flow-bar',
    children: [
      jsx('span', { children: t('ui.flow.period') + ':' }),
      ...FLOW_DAYS.map(d =>
        jsx('button', { type: 'button', className: 'ke-chip-btn', 'aria-pressed': d === days, onClick: () => setDays(d), children: t('ui.flow.days', { n: d }) }, d)
      )
    ]
  })
  if (!data) {
    return jsxs(Fragment, {
      children: [bar, jsx('div', { className: flow.error ? 'ke-error' : 'ke-muted', children: flow.error ? String(flow.error.message || flow.error) : t('ui.loading') })]
    })
  }
  return jsxs(Fragment, {
    children: [
      bar,
      jsxs('div', {
        className: 'ke-audit',
        children: [jsx('span', { className: 'ke-audit-title', children: t('ui.flow.audit.title') + '.' }), (data.audit || []).join(' ')]
      }),
      jsxs('div', {
        className: 'ke-flow-grid',
        children: [
          jsx('div', {
            className: 'ke-flow-wide',
            children: (data.time_by_board || []).length
              ? jsx(TimeChart, { rows: data.time_by_board, states: data.states, stalled: data.stalled, t })
              : jsx(Section, { title: t('ui.flow.time.title'), children: jsx(Empty, { text: t('ui.flow.empty') }) })
          }),
          jsx(QueueChart, { rows: data.queue || [], t }),
          jsx(HumanCard, { human: data.human || {}, t }),
          jsx(FailuresChart, { rows: data.failures || [], types: data.failure_types || [], t }),
          jsx(AgingChart, { buckets: data.aging || [], t })
        ]
      })
    ]
  })
}

// -- the button in the Kanban page header --------------------------------------------------------
// Rendered in the Kanban page's header, outside .ke-root: inline styles only.
const COUNT_CHIP = {
  minWidth: 16,
  padding: '0 5px',
  borderRadius: 999,
  fontSize: '0.625rem',
  lineHeight: '15px',
  textAlign: 'center',
  color: 'var(--ui-yellow)',
  background: 'color-mix(in srgb, var(--ui-yellow) 18%, transparent)'
}

function KanbanButton() {
  // the light GET /count, not the whole overview (fleet scan, infra assessment, comments)
  const badge = useQuery({ queryKey: [ID, 'count'], queryFn: () => api('/count'), refetchInterval: 30000, retry: 1 })
  const count = badge.data ? badge.data.needs_you : 0

  return jsx(Button, {
    variant: 'ghost',
    size: 'xs',
    title: BRAND,
    onClick: () => host.navigate(ROUTE),
    children: [
      jsx(Codicon, { name: 'checklist', size: '0.8rem' }, 'icon'),
      jsx('span', { children: BUTTON_LABEL }, 'label'),
      count
        ? jsx('span', { style: COUNT_CHIP, children: String(count) }, 'count')
        : null
    ]
  })
}

function currentRoute() {
  const hash = (window.location && window.location.hash) || ''
  const path = hash.replace(/^#/, '')
  const cut = path.search(/[?#]/)

  return cut === -1 ? path : path.slice(0, cut)
}

export default {
  id: 'kanban-empowered',
  name: BRAND,
  description: 'The Empowered dashboard: what needs you, running cards, coordinator actions and infrastructure, and answers typed in the app.',
  register(ctx) {
    pluginCtx = ctx

    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: ROUTE },
        render: () => jsx(EmpoweredPage, {})
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'kanban-empowered.open',
          label: BRAND,
          keywords: ['kanban', 'empowered', 'needs you', 'precisa de você', 'dashboard'],
          run: () => host.navigate(ROUTE)
        }
      }
    ])

    // The Kanban header area is new in this SDK release: feature-detected, never a named import.
    const headerArea = sdk.WORKSPACE_PAGE_HEADER_AREA ?? null
    const prefs = { nav: true, button: true }
    let disposeNav = null
    let disposeButton = null

    const syncNav = () => {
      if (prefs.nav && !disposeNav) {
        disposeNav = ctx.register({
          id: 'nav',
          area: SIDEBAR_NAV_AREA,
          order: 55,
          data: { path: ROUTE, label: NAV_LABEL, codicon: 'checklist' }
        })
      } else if (!prefs.nav && disposeNav) {
        disposeNav()
        disposeNav = null
      }
    }

    // Desktop's HashRouter navigates with history.pushState, which fires neither hashchange nor popstate.
    // So the button is registered once, with `when` (the registry re-evaluates it whenever the header area
    // is rebuilt; the Kanban page's own board switcher mounts and unmounts there), and a route watcher
    // re-registers it when the route flips without such a rebuild: hashchange (host.navigate), popstate
    // (back/forward) and a cheap 500 ms poll (sidebar, palette, keybinds).
    const onKanban = () => currentRoute() === KANBAN_ROUTE
    let lastOnKanban = onKanban()
    const registerButton = () =>
      ctx.register({
        id: 'kanban-button',
        area: headerArea,
        order: 10,
        when: onKanban,
        render: () => (onKanban() ? jsx(KanbanButton, {}) : null)
      })

    const syncButton = () => {
      const wanted = Boolean(headerArea) && prefs.button

      if (wanted && !disposeButton) {
        lastOnKanban = onKanban()
        disposeButton = registerButton()
      } else if (!wanted && disposeButton) {
        disposeButton()
        disposeButton = null
      }
    }

    const checkRoute = () => {
      const now = onKanban()

      if (now === lastOnKanban) {
        return
      }

      lastOnKanban = now

      if (disposeButton) {
        disposeButton()
        disposeButton = registerButton()
      }
    }

    const loadSettings = () =>
      ctx
        .rest('/settings')
        .then(s => {
          prefs.nav = !(s && s.show_sidebar_menu === false)
          prefs.button = !(s && s.show_kanban_button === false)
          syncNav()
          syncButton()
        })
        .catch(() => {
          // backend off: keep the defaults (the page shows the error state)
        })

    syncNav()
    syncButton()
    ctx.addEventListener(window, 'hashchange', checkRoute)
    ctx.addEventListener(window, 'popstate', checkRoute)
    ctx.setInterval(checkRoute, ROUTE_POLL_MS)
    loadSettings()
    ctx.setInterval(loadSettings, SETTINGS_POLL_MS)

    if (typeof ctx.onEvent === 'function') {
      ctx.onEvent('plugin.kanban-empowered.settings.changed', () => loadSettings())
    }

    ctx.onDispose(() => {
      if (disposeNav) {
        disposeNav()
      }

      if (disposeButton) {
        disposeButton()
      }

      disposeNav = null
      disposeButton = null
      pluginCtx = null
    })
  }
}
