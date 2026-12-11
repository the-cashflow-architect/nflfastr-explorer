import { usePlayerVersus, type PlayerVersus, type PlayerVersusParams } from '../../api/endpoints'
import { GameLink, PlayerLink, TeamLink } from '../../components/ui/EntityLink'
import { ComputedByUs, Empty } from '../../components/ui/Honesty'
import { Section, Segmented } from '../../components/ui/Page'
import { QueryBoundary } from '../../components/ui/QueryBoundary'
import { num, percent, plural, record, signed } from '../../design/format'

/**
 * The stat sheet: the players' own numbers over a span of seasons, side by side.
 *
 * Every figure is the server's — summed counts, and rates computed from those sums
 * — so this component formats and lines up, and decides nothing about the numbers.
 * Which value leads a row is carried by bold weight alone, never by colour (SPEC 6).
 */

type Row = PlayerVersus['sections'][number]['rows'][number]
type Cell = Row['values'][number]
type Player = PlayerVersus['players'][number]

type GamesKind = 'reg' | 'post' | 'all'

/** Where each computed row's formula is written out on Data & Methods. */
const ANCHORS: Record<string, string> = {
  passer_rating: 'passer-rating',
  any_a: 'any-a',
  qbr: 'qbr-pooled',
}

const GAMES_LABEL: Record<GamesKind, string> = {
  reg: 'Regular season',
  post: 'Playoffs',
  all: 'Regular season and playoffs',
}

function readInt(value: string | null): number | undefined {
  if (!value || !/^\d{4}$/.test(value)) return undefined
  return Number(value)
}

function shown(cell: Cell, perGame: boolean, row: Row): number | null {
  if (perGame && row.per_game) return cell.per_game ?? null
  return cell.value ?? null
}

function format(value: number | null, row: Row, perGame: boolean): string {
  const decimals = perGame && row.per_game ? row.decimals + 1 : row.decimals
  if (value === null) return '—'
  if (row.unit === 'percent') return percent(value, decimals)
  if (row.unit === 'epa') return signed(value, decimals)
  return num(value, decimals)
}

/** The ids whose value leads the row: none when fewer than two have one, or all agree. */
function leaders(row: Row, perGame: boolean): Set<string> {
  const values = row.values
    .map((cell) => ({ id: cell.player_id, value: shown(cell, perGame, row) }))
    .filter((entry): entry is { id: string; value: number } => entry.value !== null)
  if (values.length < 2) return new Set()
  const best = row.higher_is_better
    ? Math.max(...values.map((entry) => entry.value))
    : Math.min(...values.map((entry) => entry.value))
  const top = values.filter((entry) => entry.value === best)
  return top.length === values.length ? new Set() : new Set(top.map((entry) => entry.id))
}

export function StatSheet({
  ids,
  params,
  set,
}: {
  ids: string[]
  params: URLSearchParams
  set: (changes: Record<string, string | null>) => void
}) {
  const first = readInt(params.get('from'))
  const last = readInt(params.get('to'))
  const gamesParam = params.get('games')
  const games: GamesKind = gamesParam === 'post' || gamesParam === 'all' ? gamesParam : 'reg'
  const shared = params.get('shared') === '1'
  const perGame = params.get('per') === 'game'

  const request: PlayerVersusParams = { ids: ids.join(','), games, shared }
  if (first !== undefined) request.first = first
  if (last !== undefined) request.last = last
  const query = usePlayerVersus(request)
  const data = query.data

  const span = data?.span
  const seasonOptions: number[] = []
  if (span?.available_last) {
    for (let season = span.available_last; season >= span.available_first; season -= 1) seasonOptions.push(season)
  }
  const customSpan = first !== undefined || last !== undefined

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2">
        {span && seasonOptions.length ? (
          <div className="flex items-center gap-1.5 text-[12px]">
            <span className="text-[11px] uppercase tracking-[0.04em] text-ink-3">Seasons</span>
            <select
              aria-label="First season"
              value={span.first}
              onChange={(event) => {
                const from = Number(event.target.value)
                set({ from: String(from), to: String(Math.max(from, span.last)) })
              }}
              className="rounded-md border border-line bg-raised px-2 py-1 text-[12px]"
            >
              {seasonOptions.map((season) => (
                <option key={season} value={season}>
                  {season}
                </option>
              ))}
            </select>
            <span className="text-ink-3">to</span>
            <select
              aria-label="Last season"
              value={span.last}
              onChange={(event) => {
                const to = Number(event.target.value)
                set({ to: String(to), from: String(Math.min(to, span.first)) })
              }}
              className="rounded-md border border-line bg-raised px-2 py-1 text-[12px]"
            >
              {seasonOptions.map((season) => (
                <option key={season} value={season}>
                  {season}
                </option>
              ))}
            </select>
            {customSpan ? (
              <button
                type="button"
                onClick={() => set({ from: null, to: null })}
                className="motion-state ml-1 text-[11px] text-ink-3 hover:text-ink"
              >
                Whole careers
              </button>
            ) : null}
          </div>
        ) : null}
        <Segmented
          ariaLabel="Which games"
          options={[
            { value: 'reg', label: 'Regular season' },
            { value: 'post', label: 'Playoffs' },
            { value: 'all', label: 'Both' },
          ]}
          value={games}
          onChange={(next) => set({ games: next === 'reg' ? null : next })}
        />
        <Segmented
          ariaLabel="Every game or only shared games"
          options={[
            { value: 'every', label: 'Every game' },
            { value: 'shared', label: `Games they ${ids.length === 2 ? 'both' : 'all'} played in` },
          ]}
          value={shared ? 'shared' : 'every'}
          onChange={(next) => set({ shared: next === 'shared' ? '1' : null })}
        />
        <Segmented
          ariaLabel="Totals or per game"
          options={[
            { value: 'total', label: 'Totals' },
            { value: 'game', label: 'Per game' },
          ]}
          value={perGame ? 'game' : 'total'}
          onChange={(next) => set({ per: next === 'game' ? 'game' : null })}
        />
      </div>

      <QueryBoundary isLoading={query.isLoading} error={query.error} onRetry={() => void query.refetch()}>
        {data ? <Sheet data={data} perGame={perGame} /> : null}
      </QueryBoundary>
    </>
  )
}

function Sheet({ data, perGame }: { data: PlayerVersus; perGame: boolean }) {
  const { players, span, sections, notes } = data
  const games = (span.games as GamesKind) in GAMES_LABEL ? (span.games as GamesKind) : 'reg'
  const spanNote = [
    GAMES_LABEL[games],
    span.shared ? `only games they ${players.length === 2 ? 'both' : 'all'} played in` : null,
    perGame ? 'counts per game played; rates as they are' : null,
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <>
      {/* The visitor's chosen span, not a coverage window, so not an EraBadge: a
          single season is "2024", where the badge would say "2024 onward". */}
      <p className="mb-2 text-[11px] leading-[14px] text-ink-3">
        {span.first === span.last ? span.first : `${span.first}–${span.last}`} · {spanNote}
      </p>

      {sections.length === 0 ? (
        <Empty>
          {span.shared
            ? `These players never appeared in the same game between ${span.first} and ${span.last}${
                games === 'post' ? ' in the playoffs' : games === 'reg' ? ' in the regular season' : ''
              }, so there is nothing to line up.`
            : 'None of these players has a number to line up in this span. Widen the seasons, or switch between regular season and playoffs.'}
        </Empty>
      ) : (
        <>
          <p className="pb-2 text-[11px] leading-4 text-ink-3">
            The leading value in each row is in bold. Rates are computed from the summed counts of the span, never
            averaged across seasons.
          </p>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-[13px]">
              <thead className="sticky top-0 z-20 bg-page">
                <tr>
                  <th
                    scope="col"
                    className="sticky left-0 z-30 border-b border-line-strong bg-page px-2 py-1.5 text-left text-[11px] font-semibold uppercase tracking-[0.03em] text-ink-2"
                  >
                    {perGame ? 'Per game' : 'Totals'}
                  </th>
                  {players.map((player) => (
                    <th
                      key={player.gsis_id}
                      scope="col"
                      className="min-w-[7.5rem] border-b border-line-strong bg-page px-2 py-1.5 text-right align-bottom text-[12px] font-semibold text-ink"
                    >
                      <PlayerLink id={player.gsis_id} name={player.display_name ?? player.gsis_id} />
                      <span className="block text-[11px] font-normal text-ink-3">
                        {player.position ?? player.position_group ?? '—'}
                      </span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                <SpanRows players={players} shared={span.shared} />
                {sections.map((section) => (
                  <SectionRows key={section.id} section={section} players={players} perGame={perGame} />
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {notes.length ? (
        <ul className="mt-3 space-y-1">
          {notes.map((note) => (
            <li key={note} className="text-[11px] leading-4 text-ink-3">
              {note}
            </li>
          ))}
        </ul>
      ) : null}

      {data.shared_games && data.shared_games.count > 0 ? (
        <div className="mt-6">
          <SharedGamesList block={data.shared_games} />
        </div>
      ) : null}
    </>
  )
}

function SectionHeader({ label, span }: { label: string; span: number }) {
  return (
    <tr>
      <th
        scope="colgroup"
        colSpan={span}
        className="sticky left-0 bg-page px-2 pb-1 pt-4 text-left text-[11px] font-semibold uppercase tracking-[0.04em] text-ink-2"
      >
        {label}
      </th>
    </tr>
  )
}

function SpanRows({ players, shared }: { players: Player[]; shared: boolean }) {
  const lines: { id: string; label: string; render: (player: Player) => React.ReactNode }[] = [
    {
      id: 'seasons',
      label: 'Seasons',
      render: (player) =>
        player.seasons === 0 || player.first_season == null
          ? '—'
          : player.first_season === player.last_season
            ? String(player.first_season)
            : `${player.first_season}–${player.last_season} (${player.seasons})`,
    },
    { id: 'games', label: 'Games', render: (player) => (player.games ? num(player.games) : '—') },
    {
      id: 'teams',
      label: 'Teams',
      render: (player) =>
        player.teams.length ? (
          <span className="inline-flex flex-wrap justify-end gap-x-1.5">
            {player.teams.map((team) => (
              <TeamLink key={team} abbr={team} />
            ))}
          </span>
        ) : (
          '—'
        ),
    },
  ]
  if (shared) {
    lines.push({
      id: 'record',
      label: 'Team record in these games',
      render: (player) =>
        player.record && player.games ? record(player.record.wins, player.record.losses, player.record.ties) : '—',
    })
  }
  return (
    <>
      <SectionHeader label="In this span" span={players.length + 1} />
      {lines.map((line) => (
        <tr key={line.id} className="motion-state border-b border-row-rule hover:bg-row-hover" style={{ height: 'var(--row-h)' }}>
          <th scope="row" className="sticky left-0 z-10 bg-page px-2 text-left font-normal text-ink-2">
            {line.label}
          </th>
          {players.map((player) => (
            <td key={player.gsis_id} className="whitespace-nowrap px-2 text-right tabular-nums">
              {line.render(player)}
            </td>
          ))}
        </tr>
      ))}
    </>
  )
}

function SectionRows({
  section,
  players,
  perGame,
}: {
  section: PlayerVersus['sections'][number]
  players: Player[]
  perGame: boolean
}) {
  return (
    <>
      <SectionHeader label={section.label} span={players.length + 1} />
      {section.rows.map((row) => {
        const lead = leaders(row, perGame)
        return (
          <tr key={row.id} className="motion-state border-b border-row-rule hover:bg-row-hover" style={{ height: 'var(--row-h)' }}>
            <th scope="row" className="sticky left-0 z-10 bg-page px-2 text-left font-normal text-ink-2">
              <span
                title={row.definition ?? undefined}
                className={row.definition ? 'underline decoration-dotted underline-offset-2' : undefined}
              >
                {row.label}
              </span>
              {row.computed_by_us && row.formula ? <ComputedByUs formula={row.formula} anchor={ANCHORS[row.id]} /> : null}
              {row.window_note && row.first_season ? (
                <span title={row.window_note} className="ml-1.5 whitespace-nowrap text-[11px] text-ink-3">
                  from {row.first_season}
                </span>
              ) : null}
            </th>
            {players.map((player) => {
              const cell = row.values.find((candidate) => candidate.player_id === player.gsis_id)
              const value = cell ? shown(cell, perGame, row) : null
              return (
                <td
                  key={player.gsis_id}
                  title={cell?.pooled ? 'ESPN publishes QBR one season at a time; this span is weighted by plays.' : undefined}
                  className={`whitespace-nowrap px-2 text-right tabular-nums ${
                    lead.has(player.gsis_id) ? 'font-semibold text-ink' : value === null ? 'text-ink-3' : ''
                  }`}
                >
                  {format(value, row, perGame)}
                  {cell?.pooled ? <span className="ml-0.5 align-super text-[9px] text-ink-3">ƒ</span> : null}
                </td>
              )
            })}
          </tr>
        )
      })}
    </>
  )
}

function SharedGamesList({ block }: { block: NonNullable<PlayerVersus['shared_games']> }) {
  return (
    <Section
      title="The games"
      count={`${block.count} ${plural(block.count, 'game')}`}
      note={block.truncated ? `The latest ${block.games.length} of ${block.count}; the sheet counts all of them.` : undefined}
      collapsible
      pageKey="compare"
      sectionKey="shared-games"
    >
      <ul className="divide-y divide-row-rule text-[13px]">
        {block.games.map((game) => (
          <li key={game.game_id} className="flex flex-wrap items-baseline gap-x-3 py-1.5">
            <span className="w-52 shrink-0 text-[12px] text-ink-3">
              {game.season} · {game.round ?? `Week ${game.week}`}
            </span>
            <GameLink gameId={game.game_id} className="tabular-nums">
              {game.away_team} {game.away_score ?? '—'} at {game.home_team} {game.home_score ?? '—'}
            </GameLink>
          </li>
        ))}
      </ul>
    </Section>
  )
}
