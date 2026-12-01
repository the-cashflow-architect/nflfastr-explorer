/**
 * The app's device-only paths, on a stand-in for the device.
 *
 * Every other review runs in a browser, where isNativePlatform() is false and
 * none of this code runs. That is how a build once shipped with a launch screen
 * nothing ever dismissed: typecheck, lint, the production build and a browser
 * sweep of every route all passed, and on an iPhone the app would have sat on
 * its logo forever, swallowing every touch.
 *
 * So this installs a stub of Capacitor's native bridge — enough for
 * @capacitor/core to believe it is on iOS and for each plugin call to be
 * recorded — and checks what only a device would show:
 *
 *   the launch screen is dismissed, and the status bar set, on the first frame
 *   export buttons, which cannot work in the iOS web view, are not offered
 *   "copy a link" copies the public website address, not capacitor://localhost,
 *   and says whether it worked
 *   the bundled first-launch figures still open a fresh install weeks later
 *   one page that throws does not leave every later page blank
 *
 * API calls go to the local fixture API, as `npm run review` does. Nothing
 * reaches the network.
 *
 * Run: node scripts/review-native.mjs   (after `npm run build`; the fixture API on :8000)
 */
import { chromium, devices } from 'playwright'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { extname, join } from 'node:path'

const DIST = join(process.cwd(), 'dist')
const API = process.env.API || 'http://127.0.0.1:8000'
const TYPES = {
  '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
  '.woff2': 'font/woff2', '.png': 'image/png', '.svg': 'image/svg+xml',
}
const LEADERBOARD = '/leaders/passing/passing_yards?scope=season&season_min=2024&season_max=2024'

const server = createServer(async (req, res) => {
  const path = decodeURIComponent(new URL(req.url, 'http://x').pathname)
  for (const candidate of [join(DIST, path), join(DIST, 'index.html')]) {
    try {
      const body = await readFile(candidate)
      res.writeHead(200, { 'Content-Type': TYPES[extname(candidate)] ?? 'application/octet-stream' })
      return res.end(body)
    } catch { /* fall through to the SPA entry */ }
  }
  res.writeHead(404).end()
})
await new Promise((r) => server.listen(0, '127.0.0.1', r))
const base = `http://127.0.0.1:${server.address().port}`

// CHROMIUM wins; then the stable link the cloud container keeps pointed at
// whichever build it ships (a pinned build number went stale); then Playwright's own.
const BUNDLED = [process.env.CHROMIUM, '/opt/pw-browsers/chromium'].find((p) => p && existsSync(p))
const browser = await chromium.launch(BUNDLED ? { executablePath: BUNDLED } : {})
const problems = []

/** Enough of Capacitor's native bridge for @capacitor/core to believe it is on iOS. */
function nativeBridge() {
  const calls = []
  window.__calls = calls
  window.webkit = { messageHandlers: { bridge: { postMessage() {} } } }
  const methods = (...names) => names.map((name) => ({ name, rtype: 'promise' }))
  window.Capacitor = {
    PluginHeaders: [
      { name: 'SplashScreen', methods: methods('show', 'hide') },
      { name: 'StatusBar', methods: methods('setStyle', 'show', 'hide') },
      { name: 'Network', methods: methods('getStatus', 'addListener', 'removeAllListeners') },
    ],
    nativePromise: (plugin, method, options) => {
      calls.push({ plugin, method, options })
      if (plugin === 'Network' && method === 'getStatus') return Promise.resolve({ connected: true, connectionType: 'wifi' })
      return Promise.resolve({})
    },
    nativeCallback: () => String(Math.random()),
  }
}

const ctx = await browser.newContext({ ...devices['iPhone 15 Pro'], permissions: ['clipboard-read', 'clipboard-write'] })
await ctx.addInitScript(nativeBridge)
// The built app points at the production API; send it to the fixture instead.
// Headshots and logos come from outside hosts; a device fetches them, this
// does not. (One handler: Playwright tries the last-registered route first.)
await ctx.route('**/*', async (route) => {
  const url = new URL(route.request().url())
  if (url.pathname.startsWith('/api/')) {
    try {
      const response = await route.fetch({ url: `${API}${url.pathname}${url.search}` })
      return await route.fulfill({ response, headers: { ...response.headers(), 'access-control-allow-origin': '*' } })
    } catch {
      return await route.abort()
    }
  }
  if (url.hostname === '127.0.0.1') return await route.continue()
  return await route.abort()
})

const page = await ctx.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))

await page.goto(base + '/', { waitUntil: 'networkidle' })
await page.waitForTimeout(500)
const launch = await page.evaluate(() => window.__calls)
if (!launch.some((c) => c.plugin === 'SplashScreen' && c.method === 'hide')) {
  problems.push('the launch screen is never dismissed — the app would sit on its logo, ignoring every touch')
}
const style = launch.find((c) => c.plugin === 'StatusBar' && c.method === 'setStyle')
if (!style) problems.push('the status bar style is never set')

await page.goto(base + LEADERBOARD, { waitUntil: 'networkidle' })
await page.waitForTimeout(500)
const text = await page.evaluate(() => document.body.innerText)
if (text.length < 500) problems.push(`the leaderboard is nearly empty on a device (${text.length} chars) — is the fixture API on ${API}?`)
if (await page.getByRole('button', { name: 'Export as CSV' }).count()) problems.push('"Export as CSV" is offered on a device, where it cannot save anything')
if (await page.getByRole('button', { name: 'Export JSON' }).count()) problems.push('"Export JSON" is offered on a device, where it cannot save anything')

const copy = page.getByRole('button', { name: 'Copy a link to this view' }).first()
if (await copy.count()) {
  await copy.click()
  const copied = await page.evaluate(() => navigator.clipboard.readText())
  if (!copied.startsWith('https://')) problems.push(`"Copy a link" copied ${copied || 'nothing'}, which opens nothing for whoever it is sent to`)
  // Said either way: silence left people pasting nothing, or tapping again to be sure.
  if (!(await page.getByText('Link copied').count())) problems.push('"Copy a link" worked but said nothing')
  const noClipboard = await ctx.newPage()
  await noClipboard.addInitScript(() => Object.defineProperty(Navigator.prototype, 'clipboard', { get: () => undefined }))
  await noClipboard.goto(base + LEADERBOARD, { waitUntil: 'networkidle' })
  await noClipboard.getByRole('button', { name: 'Copy a link to this view' }).first().click()
  await noClipboard.waitForTimeout(300)
  if (!(await noClipboard.getByText('Couldn’t copy').count())) problems.push('"Copy a link" with no clipboard available failed without a word')
  await noClipboard.close()
} else {
  problems.push('no "Copy a link to this view" button on the leaderboard')
}

/* ---- pinch-zoom on, and no jump into a focused field ----
   The same index.html is the public website. Switching zoom off to stop iOS
   zooming into small fields took zoom away from every visitor whose browser
   obeys it; a 16px floor on touch screens stops the jump instead. */
const viewport = await page.evaluate(() => document.querySelector('meta[name="viewport"]')?.content ?? '')
if (/user-scalable\s*=\s*(no|0)|maximum-scale/.test(viewport)) problems.push(`pinch-zoom is switched off (viewport "${viewport}"), on the website as well as the app`)
const smallFields = []
const measureFields = (where) =>
  page.evaluate((label) => {
    const fields = document.querySelectorAll("input:not([type='checkbox']):not([type='radio']):not([type='range']), select, textarea")
    return [...fields]
      .filter((f) => f.getClientRects().length && parseFloat(getComputedStyle(f).fontSize) < 16)
      .map((f) => `${label} ${f.tagName.toLowerCase()}${f.getAttribute('aria-label') ? ` "${f.getAttribute('aria-label')}"` : ''} at ${getComputedStyle(f).fontSize}`)
  }, where)
for (const path of ['/finder', '/teams?season=2024', LEADERBOARD]) {
  await page.goto(base + path, { waitUntil: 'networkidle' })
  smallFields.push(...(await measureFields(path)))
}
await page.goto(base + '/', { waitUntil: 'networkidle' })
await page.click('#home-search')
await page.waitForSelector('[role="dialog"] input', { timeout: 5000 }).catch(() => {})
smallFields.push(...(await measureFields('search palette')))
if (smallFields.length) problems.push(`fields iOS will zoom into when focused (under 16px): ${smallFields.slice(0, 5).join('; ')}`)

for (const e of errors) problems.push(`page error on a device: ${e}`)

/* ---- one page that throws must not blank every page after it ----
   The page's error boundary lives in the shell, which stays mounted, and once
   it caught an error it showed "could not be displayed" on every later route.
   On the web a reload clears that; the app has no reload button. The seasons
   answer is given a shape the page cannot read, then the visitor taps Teams. */
{
  const broken = await browser.newContext({ ...devices['iPhone 15 Pro'] })
  await broken.addInitScript(nativeBridge)
  await broken.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/seasons') return await route.fulfill({ contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: '{"seasons": 27}' })
    if (url.pathname.startsWith('/api/')) {
      try {
        const response = await route.fetch({ url: `${API}${url.pathname}${url.search}` })
        return await route.fulfill({ response, headers: { ...response.headers(), 'access-control-allow-origin': '*' } })
      } catch {
        return await route.abort()
      }
    }
    if (url.hostname === '127.0.0.1') return await route.continue()
    return await route.abort()
  })
  const p = await broken.newPage()
  await p.goto(base + '/seasons', { waitUntil: 'networkidle' })
  await p.waitForTimeout(500)
  const threw = /could not be displayed/.test(await p.evaluate(() => document.querySelector('main')?.innerText ?? ''))
  await p.getByRole('link', { name: 'Teams', exact: true }).first().click()
  await p.waitForTimeout(1500)
  const after = await p.evaluate(() => document.querySelector('main')?.innerText ?? '')
  if (!threw) problems.push('the error-boundary check could not make the seasons page throw — the check itself needs updating')
  else if (/could not be displayed/.test(after)) problems.push('after one page threw, the next page tapped still said "could not be displayed" — the app would need a force-quit')
  await broken.close()
}

/* ---- no NFL logos or player photos inside the app ----
   Adam's decision (29 September 2026): the club logos are trademarks and the
   headshots come from the NFL's own servers, with no licence behind either,
   so the app shows the abbreviation or initials instead. The website keeps
   them. The fixture's image URLs point nowhere real, so this context rewrites
   them to the hosts production uses, and then no image may be asked for from
   any host but the app's own. */
{
  const LEAGUE = /static\.www\.nfl\.com|nflverse|githubusercontent\.com|espncdn\.com/
  const marks = await browser.newContext({ ...devices['iPhone 15 Pro'] })
  await marks.addInitScript(nativeBridge)
  await marks.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname.startsWith('/api/')) {
      try {
        const response = await route.fetch({ url: `${API}${url.pathname}${url.search}` })
        const body = (await response.text())
          .replace(/https:\/\/example\.invalid\/(\d+)\.png/g, 'https://static.www.nfl.com/image/upload/f_auto,q_auto/league/fixture$1')
          .replace(/https:\/\/example\.invalid\/([A-Z]+)(?:-[a-z]+)?\.png/g, 'https://github.com/nflverse/nflverse-pbp/raw/master/squared_logos/$1.png')
        return await route.fulfill({ response, body, headers: { ...response.headers(), 'access-control-allow-origin': '*' } })
      } catch {
        return await route.abort()
      }
    }
    if (url.hostname === '127.0.0.1') return await route.continue()
    return await route.abort()
  })
  const p = await marks.newPage()
  const offsite = new Set()
  p.on('request', (r) => {
    const url = new URL(r.url())
    if (url.hostname !== '127.0.0.1' && (r.resourceType() === 'image' || LEAGUE.test(url.hostname))) offsite.add(url.hostname)
  })
  const imgs = []
  for (const path of ['/', '/teams?season=2024', '/teams/KC', '/games/2024_01_BUF_KC', '/players/00-0000000']) {
    await p.goto(base + path, { waitUntil: 'networkidle' })
    imgs.push(...(await p.evaluate(() => [...document.images].map((i) => i.src).filter((src) => !src.startsWith(location.origin)))))
  }
  await p.click('#home-search').catch(async () => {
    await p.goto(base + '/', { waitUntil: 'networkidle' })
    await p.click('#home-search')
  })
  await p.type('[role="dialog"] input', 'player', { delay: 30 })
  await p.waitForTimeout(1500)
  imgs.push(...(await p.evaluate(() => [...document.images].map((i) => i.src).filter((src) => !src.startsWith(location.origin)))))
  if (offsite.size) problems.push(`the app asked ${[...offsite].join(', ')} for images — it must show no NFL logos or player photos`)
  if (imgs.length) problems.push(`the app rendered ${imgs.length} league image(s), e.g. ${imgs[0]}`)
  await marks.close()
}

/* ---- the bundled first-launch figures, installed long after the build ----
   The snapshot carried the moment `npm run ios` ran as its timestamp, and the
   persister discards one older than 21 days, so an install three weeks after
   the build opened on the cold start the seed exists to prevent. This installs
   a seed built 30 days ago onto an empty device with the server unreachable. */
const seedPath = join(DIST, 'seed-cache.json')
let seedNote = ''
if (existsSync(seedPath)) {
  const seed = JSON.parse(await readFile(seedPath, 'utf8'))
  const month = 30 * 24 * 60 * 60 * 1000
  seed.timestamp -= month
  for (const q of seed.clientState.queries) {
    q.state.dataUpdatedAt -= month
    if (q.dehydratedAt) q.dehydratedAt -= month
  }
  const late = await browser.newContext({ ...devices['iPhone 15 Pro'] })
  await late.addInitScript(nativeBridge)
  await late.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/seed-cache.json') return await route.fulfill({ contentType: 'application/json', body: JSON.stringify(seed) })
    if (url.hostname === '127.0.0.1' && !url.pathname.startsWith('/api/')) return await route.continue()
    return await route.abort()
  })
  const first = await late.newPage()
  await first.goto(base + '/', { waitUntil: 'domcontentloaded' })
  await first.waitForTimeout(4000)
  const home = await first.evaluate(() => document.body.innerText)
  const bar = await first.evaluate(() => document.querySelector('.freshness-banner')?.textContent ?? '')
  if (!/Super Bowl|Standings/.test(home)) problems.push('a fresh install 30 days after the build opened on nothing — the bundled figures had expired')
  else if (!/saved/.test(bar)) problems.push(`a fresh install showed the bundled figures without dating them (bar: ${JSON.stringify(bar)})`)
  seedNote = ` bundled figures open a month after the build (${JSON.stringify(bar)}).`
  await late.close()
} else {
  seedNote = ' (No seed-cache.json in dist, so the first-launch check was SKIPPED: build one with `npm run seed` before `npm run build`.)'
}

await browser.close()
server.close()

if (problems.length) {
  console.error(`\n${problems.length} problem(s) on the device path:`)
  problems.forEach((p) => console.error(`  · ${p}`))
  process.exit(1)
}
console.log(`\nDevice review passed: launch screen dismissed, status bar set, no dead export buttons, shared links are public;${seedNote}`)
