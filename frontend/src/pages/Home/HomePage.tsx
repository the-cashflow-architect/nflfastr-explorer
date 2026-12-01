import {
  BarChart3,
  ClipboardList,
  GitCompare,
  ListOrdered,
  Search,
  ShieldHalf,
  SlidersHorizontal,
  Users,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useCoverageQuery, useSeasonHub, useWeekScoreboard } from '../../api/endpoints'
import { SearchPalette } from '../../components/search/SearchLauncher'
import { QueryBoundary } from '../../components/ui/QueryBoundary'
import { StandingsPeek } from './StandingsPeek'
import { WeekStrip } from './WeekStrip'

/**
 * The five-second-glance test for the whole product: one oversized search
 * field (the only accent-coloured element on the page), a few real links to
 * prove the data is real, last week's scores, a standings peek, and a way to
 * every top-level route. Nothing here requires a page load to explore one
 * level deeper.
 */


export function HomePage() {
  const coverage = useCoverageQuery()
  const cov = coverage.data
  // The newest season with a result — the one under way, from its first game
  // until the next season's. This once preferred the last *finished* season,
  // so from September to February the front page led with last year's Super
  // Bowl and last year's standings.
  const season = cov?.latest_season_with_games ?? cov?.latest_completed_season ?? null
  const inProgress = season !== null && season !== (cov?.latest_completed_season ?? null)

  const seasonHub = useSeasonHub(season ?? undefined)
  const weeks = seasonHub.data?.weeks ?? []
  // The newest week with a score, not the last week on the schedule.
  const latestWeek = seasonHub.data?.latest_played_week ?? undefined
  // Same query key WeekStrip opens with — React Query serves this from the
  // same cache entry rather than firing a second request.
  const latestWeekQuery = useWeekScoreboard(season ?? undefined, latestWeek)

  const chips = useMemo(
    () => buildChips(latestWeekQuery.data, seasonHub.data?.standings, season, seasonHub.data?.leaders),
    [latestWeekQuery.data, seasonHub.data, season],
  )

  return (
    <div>
      <SearchHero />

      {chips.length ? (
        <div className="mb-8 flex flex-wrap items-center justify-center gap-x-4 gap-y-1.5">
          {chips.map((chip) => (
            <Link
              key={chip.key}
              to={chip.to}
              className="text-[12px] text-ink-2 no-underline hover:text-accent hover:underline"
            >
              {chip.label}
            </Link>
          ))}
        </div>
      ) : null}

      <QueryBoundary
        isLoading={coverage.isLoading || seasonHub.isLoading}
        error={coverage.error ?? seasonHub.error}
        onRetry={() => {
          void coverage.refetch()
          void seasonHub.refetch()
        }}
        isEmpty={!season || !seasonHub.data}
        emptyMessage="Season data is not available right now."
      >
        {season && seasonHub.data ? (
          <>
            <WeekStrip season={season} weeks={weeks} opensOn={latestWeek} />
            <StandingsPeek season={season} standings={seasonHub.data.standings} inProgress={inProgress} />
          </>
        ) : null}
      </QueryBoundary>

      <EntryTiles />

    </div>
  )
}

function SearchHero() {
  const [open, setOpen] = useState(false)
  // The first letter typed into the focused hero, handed on so it is not lost.
  const [typed, setTyped] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    // Autofocus is a desktop courtesy — on a phone it would pop the keyboard
    // over half the page before a visitor has decided they want it.
    if (window.matchMedia('(min-width: 768px)').matches) inputRef.current?.focus()
  }, [])

  const openWith = (text: string) => {
    setTyped(text)
    setOpen(true)
  }

  return (
    <div className="py-10 text-center sm:py-14">
      <div className="mx-auto max-w-xl">
        <label htmlFor="home-search" className="sr-only">
          Find any player, team, or game
        </label>
        <div className="relative">
          <Search className="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-ink-3" />
          <input
            id="home-search"
            ref={inputRef}
            type="text"
            readOnly
            // Opens on a click, Enter, Space or the first letter typed — never
            // on focus. The palette hands focus back to this input when it
            // closes, so opening on focus reopened it the instant it closed:
            // Escape and a tap outside did nothing, and at 768px and up, where
            // the input is focused on load, it was open before anyone touched it.
            onClick={() => openWith('')}
            onKeyDown={(event) => {
              if (event.metaKey || event.ctrlKey || event.altKey) return
              if (event.key === 'Enter' || event.key === ' ' || event.key === '/') {
                event.preventDefault()
                openWith('')
              } else if (event.key.length === 1) {
                event.preventDefault()
                openWith(event.key)
              }
            }}
            placeholder="Find any player, team, or game"
            className="motion-state w-full cursor-pointer rounded-xl border border-line bg-raised py-4 pl-12 pr-4 text-[16px] outline-none placeholder:text-ink-3 focus:border-accent focus:ring-2 focus:ring-accent/30 sm:text-[18px]"
          />
        </div>
      </div>
      {open ? <SearchPalette initialQuery={typed} onClose={() => setOpen(false)} /> : null}
    </div>
  )
}

interface Chip {
  key: string
  label: string
  to: string
}

function buildChips(
  week: ReturnType<typeof useWeekScoreboard>['data'],
  standings: NonNullable<ReturnType<typeof useSeasonHub>['data']>['standings'] | undefined,
  season: number | null,
  leaders?: NonNullable<ReturnType<typeof useSeasonHub>['data']>['leaders'],
): Chip[] {
  const chips: Chip[] = []

  // A season leader, not a single week's EPA leader. The latter is whoever had
  // one good afternoon, and a home page that offers an unfamiliar name as its
  // worked example teaches nothing about what the search box is for.
  const seasonLeader = leaders?.passing?.[0] ?? leaders?.rushing?.[0] ?? leaders?.receiving?.[0]
  const weekLeader = week?.week_leaders?.by_epa?.[0]
  const player = seasonLeader?.gsis_id ? seasonLeader : weekLeader
  if (player?.gsis_id && player.player) {
    chips.push({ key: 'player', label: player.player, to: `/players/${player.gsis_id}` })
  }

  if (standings && season) {
    const leader = standings.groups
      .flatMap((group) => group.teams)
      .filter((team) => team.division_rank === 1 && team.pct !== null && team.pct !== undefined)
      .sort((a, b) => (b.pct ?? 0) - (a.pct ?? 0))[0]
    if (leader) {
      chips.push({ key: 'team', label: leader.abbr, to: `/teams/${leader.abbr}/${season}` })
    }
  }

  const played = week?.games.filter((g) => g.played && g.home_score !== null && g.away_score !== null) ?? []
  const marquee = [...played].sort(
    (a, b) => Math.abs(b.biggest_play?.wpa ?? 0) - Math.abs(a.biggest_play?.wpa ?? 0),
  )[0]
  if (marquee) {
    // Guaranteed non-null by the `played` filter above.
    chips.push({
      key: 'game',
      label: `${marquee.away.abbr} ${marquee.away_score!}–${marquee.home_score!} ${marquee.home.abbr}`,
      to: `/games/${marquee.game_id}`,
    })
  }

  return chips
}

// Copy deliberately names no year: the real floor (modern-era stats vs. the
// deeper draft archive) lives in /api/coverage, not in this file.
const ENTRY_TILES = [
  { to: '/players', label: 'Players', copy: 'Every modern-era player, searchable and sortable.', icon: Users },
  { to: '/teams', label: 'Teams', copy: 'All 32 franchises, season by season.', icon: ShieldHalf },
  { to: '/seasons', label: 'Seasons', copy: 'Every modern-era season, one page each.', icon: ClipboardList },
  { to: '/leaders', label: 'Leaders', copy: 'Leaderboards across career, season and game scope.', icon: ListOrdered },
  { to: '/draft', label: 'Draft', copy: 'Every draft class in our archive, round by round.', icon: BarChart3 },
  { to: '/finder', label: 'Finder', copy: 'Build any leaderboard, split or streak yourself.', icon: SlidersHorizontal },
  { to: '/compare', label: 'Compare', copy: 'Line up two to six players or teams side by side.', icon: GitCompare },
]

function EntryTiles() {
  return (
    <div className="mb-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
      {ENTRY_TILES.map(({ to, label, copy, icon: Icon }) => (
        <Link
          key={to}
          to={to}
          className="motion-state rounded-lg border border-line bg-raised px-3 py-3 no-underline hover:border-line-strong"
        >
          <span className="flex items-center gap-1.5 text-[13px] font-medium text-ink">
            <Icon className="h-4 w-4 text-ink-3" />
            {label}
          </span>
          <span className="mt-1 block text-[11px] leading-4 text-ink-3">{copy}</span>
        </Link>
      ))}
    </div>
  )
}

