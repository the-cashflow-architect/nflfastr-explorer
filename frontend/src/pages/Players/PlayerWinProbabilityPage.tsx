import { useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { DataTable, type Column } from '../../components/ui/DataTable'
import { downloadCsv } from '../../components/ui/downloadCsv'
import { TeamLink } from '../../components/ui/EntityLink'
import { ComputedByUs, EraBadge, SoFar } from '../../components/ui/Honesty'
import { PageHeader, Section, Segmented } from '../../components/ui/Page'
import { QueryBoundary } from '../../components/ui/QueryBoundary'
import { useCrumbLabel } from '../../components/shell/useCrumbLabel'
import { num, ordinal, plural, signed } from '../../design/format'
import { usePlayerHub, usePlayerWinProbability, type PlayerWinProbability } from '../../api/endpoints'
import { PlayerMiniHeader } from './blocks/PlayerHeader'

/**
 * A quarterback season by season, with garbage time in or out, and every number
 * ranked.
 *
 * Two questions, one screen. "How did he play once the game was decided?" is the
 * win-probability window: every figure is re-pooled from the plays inside it.
 * "Is that good?" is the percentile beside each number and the scale above the
 * table: what the bottom tenth, the middle and the top tenth of qualified
 * quarterbacks looked like in the same window. QBR is ESPN's and cannot be
 * windowed, so it is shown unfiltered and says so.
 */

const PRESETS = [
  { value: '0-100', label: 'All plays' },
  { value: '5-95', label: '5–95%' },
  { value: '10-90', label: '10–90%' },
  { value: '20-80', label: '20–80%' },
]

const GAMES = [
  { value: 'reg', label: 'Regular season' },
  { value: 'post', label: 'Playoffs' },
  { value: 'final', label: 'Final playoff game' },
]

type Data = PlayerWinProbability
type Row = NonNullable<Data['rows']>[number]
type Scale = NonNullable<Data['cohort']>['scale'][number]
type Metric = 'qbr' | 'epa_per_play' | 'passer_rating' | 'td_int'

/** A table row, or the career line beneath it. */
type TableRow = Row & { total?: boolean }

function parseWindow(raw: string | null): [number, number] {
  const match = /^(\d{1,3})-(\d{1,3})$/.exec(raw ?? '')
  if (!match) return [0, 100]
  const lo = Math.round(Number(match[1]) / 5) * 5
  const hi = Math.round(Number(match[2]) / 5) * 5
  return lo >= 0 && hi <= 100 && lo < hi ? [lo, hi] : [0, 100]
}

export function PlayerWinProbabilityPage() {
  const { gsisId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const hubQuery = usePlayerHub(gsisId)
  const hub = hubQuery.data

  const games = GAMES.some((g) => g.value === params.get('games')) ? (params.get('games') as string) : 'reg'
  const [lo, hi] = parseWindow(params.get('wp'))
  // The slider moves on every step; the address and the request follow once it
  // has settled, so a drag is one request and not twenty.
  const [draft, setDraft] = useState<[number, number]>([lo, hi])
  useEffect(() => setDraft([lo, hi]), [lo, hi])

  const set = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value === null) next.delete(key)
    else next.set(key, value)
    setParams(next, { replace: true })
  }
  const commit = (a: number, b: number) => set('wp', a === 0 && b === 100 ? null : `${a}-${b}`)

  useEffect(() => {
    if (draft[0] === lo && draft[1] === hi) return
    const timer = window.setTimeout(() => commit(draft[0], draft[1]), 250)
    return () => window.clearTimeout(timer)
    // commit is rebuilt each render from the current params; the draft is the trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft])

  const query = usePlayerWinProbability(gsisId, { games, lo, hi })
  const data = query.data

  useCrumbLabel(
    `/players/${gsisId}/win-probability`,
    hub ? `${hub.identity.display_name} · Win probability` : undefined,
  )

  return (
    <>
      <PlayerMiniHeader hub={hub} gsisId={gsisId} section="Win probability" />
      <PageHeader
        title="Win probability"
        meta="Season by season, with garbage time in or out · every number ranked against qualified quarterbacks"
      />

      <div className="mt-3 flex flex-wrap items-start gap-x-6 gap-y-3">
        <Segmented options={GAMES} value={games} onChange={(value) => set('games', value)} ariaLabel="Games" />
        <WindowControl
          lo={draft[0]}
          hi={draft[1]}
          onChange={(a, b) => setDraft([a, b])}
          onPreset={(a, b) => {
            setDraft([a, b])
            commit(a, b)
          }}
        />
      </div>

      <div className={`mt-4 ${query.isPlaceholderData ? 'opacity-60 transition-opacity' : ''}`} aria-busy={query.isFetching}>
        <QueryBoundary isLoading={query.isLoading} error={query.error} onRetry={() => void query.refetch()}>
          {data ? <Body data={data} gsisId={gsisId} /> : null}
        </QueryBoundary>
      </div>
    </>
  )
}

/** Two thumbs on one track, in 5% steps, with the four windows people ask for. */
function WindowControl({
  lo,
  hi,
  onChange,
  onPreset,
}: {
  lo: number
  hi: number
  onChange: (lo: number, hi: number) => void
  onPreset: (lo: number, hi: number) => void
}) {
  return (
    <div className="min-w-[16rem] max-w-md flex-1">
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor="wp-lo" className="text-[12px] text-ink-2">
          Win probability at the snap
        </label>
        <span className="text-[12px] font-medium tabular-nums">{lo === 0 && hi === 100 ? 'All plays' : `${lo}% to ${hi}%`}</span>
      </div>
      <div className="wp-range relative mt-1 h-6">
        <div className="absolute inset-x-0 top-[11px] h-[3px] rounded-full bg-track" aria-hidden />
        <div
          className="absolute top-[11px] h-[3px] rounded-full bg-ink-2"
          style={{ left: `${lo}%`, width: `${hi - lo}%` }}
          aria-hidden
        />
        <input
          id="wp-lo"
          type="range"
          min={0}
          max={100}
          step={5}
          value={lo}
          aria-label="Lowest win probability counted"
          aria-valuetext={`${lo}%`}
          onChange={(event) => onChange(Math.min(Number(event.target.value), hi - 5), hi)}
        />
        <input
          type="range"
          min={0}
          max={100}
          step={5}
          value={hi}
          aria-label="Highest win probability counted"
          aria-valuetext={`${hi}%`}
          onChange={(event) => onChange(lo, Math.max(Number(event.target.value), lo + 5))}
        />
      </div>
      <div className="mt-1.5">
        <Segmented
          options={PRESETS}
          value={`${lo}-${hi}`}
          onChange={(value) => {
            const [a, b] = value.split('-').map(Number)
            onPreset(a, b)
          }}
          ariaLabel="Win-probability presets"
        />
      </div>
    </div>
  )
}

function Body({ data, gsisId }: { data: Data; gsisId: string }) {
  if (data.unavailable) {
    return (
      <div className="max-w-2xl rounded-md border border-line bg-raised px-3 py-3 text-[13px]">
        <p className="font-medium">{data.unavailable.reason}</p>
        <p className="mt-1 text-ink-2">{data.unavailable.why}</p>
      </div>
    )
  }
  const rows = data.rows ?? []
  if (!rows.length) {
    return (
      <p className="px-1 py-6 text-[13px] text-ink-3">
        {data.note ?? 'Nothing on file for this player in this scope.'}{' '}
        The season-by-season box line is on <Link to={`/players/${gsisId}`}>the overview</Link>.
      </p>
    )
  }
  const scale = data.cohort?.scale ?? []
  const unit = data.cohort?.unit ?? 'season'

  return (
    <>
      <Section
        title="How good is that?"
        note={data.cohort ? `${plural(data.cohort.size, `qualified quarterback ${unit}`)} in this window` : undefined}
      >
        <ScaleTable scale={scale} unit={unit} filtered={data.filtered} />
        <p className="mt-2 max-w-3xl text-[11px] leading-4 text-ink-3">
          {data.cohort?.qualification}
          <ComputedByUs
            formula="Percentile: the share of the qualified cohort, measured in the same window, that this number beats"
            anchor="win-probability"
          />
        </p>
      </Section>

      <Section
        title={{ reg: 'Regular season, by season', post: 'Playoffs, by season', final: 'Final playoff game of each season' }[data.games] ?? 'By season'}
        note={data.filtered ? `Plays between ${data.lo}% and ${data.hi}% win probability` : 'Every play'}
      >
        <SeasonTable data={data} gsisId={gsisId} />
      </Section>
    </>
  )
}

function fmt(metric: Metric, value: number | null | undefined, noInt?: boolean): string {
  if (value === null || value === undefined) return metric === 'td_int' && noInt ? 'No INT' : '—'
  if (metric === 'epa_per_play') return signed(value, 3)
  return num(value, 1)
}

function ScaleTable({ scale, unit, filtered }: { scale: Scale[]; unit: string; filtered: boolean }) {
  const columns: Column<Scale>[] = [
    {
      id: 'metric',
      header: 'Stat',
      width: '10rem',
      render: (row) => (
        <span>
          {row.label}
          {!row.filterable && filtered ? <span className="ml-1.5 text-[11px] text-ink-3">every play</span> : null}
        </span>
      ),
    },
    {
      id: 'p10',
      header: 'Bottom 10%',
      help: `The 10th percentile: nine in ten qualified quarterback ${unit}s were better.`,
      align: 'right',
      render: (row) => fmt(row.metric as Metric, row.p10, row.metric === 'td_int'),
    },
    {
      id: 'median',
      header: 'Median',
      help: `The middle qualified quarterback ${unit}.`,
      align: 'right',
      render: (row) => fmt(row.metric as Metric, row.median, row.metric === 'td_int'),
    },
    {
      id: 'p90',
      header: 'Top 10%',
      help: `The 90th percentile: better than nine in ten qualified quarterback ${unit}s.`,
      align: 'right',
      render: (row) => fmt(row.metric as Metric, row.p90, row.metric === 'td_int'),
    },
    {
      id: 'n',
      header: 'Cohort',
      align: 'right',
      render: (row) =>
        row.n ? (
          <span>
            {num(row.n, 0)}
            {row.first_season && row.last_season ? (
              <span className="ml-1.5 text-[11px] text-ink-3">
                {row.first_season === row.last_season ? row.first_season : `${row.first_season}–${row.last_season}`}
              </span>
            ) : null}
          </span>
        ) : (
          <span className="text-ink-3">—</span>
        ),
    },
  ]
  const tdInt = scale.find((s) => s.metric === 'td_int')
  return (
    <DataTable
      rows={scale}
      columns={columns}
      rowKey={(row) => row.metric}
      stickyFirstColumn={false}
      emptyMessage="No qualified quarterback in this window to compare with."
      caption={
        tdInt?.no_int_share && (tdInt.p10 == null || tdInt.median == null || tdInt.p90 == null) ? (
          <>
            {`“No INT” means the cut falls among the ${num(tdInt.no_int_share * 100, 0)}% of the cohort with no interception, who rank above every ratio.`}
          </>
        ) : undefined
      }
    />
  )
}

function Ranked({
  metric,
  value,
  row,
  unit,
  cohort,
  noInt,
}: {
  metric: Metric
  value: number | null | undefined
  row: TableRow
  unit: string
  cohort: number
  noInt?: boolean
}) {
  const text = fmt(metric, value, noInt)
  if (row.total) return <>{text}</>
  const pct = row.percentiles?.[metric]
  if (pct === null || pct === undefined) {
    return <span className={value === null || value === undefined ? 'text-ink-3' : undefined}>{text}</span>
  }
  // Floor, not round: 99.7 is "better than 99%", and only the best in the
  // cohort is the best.
  const rank = Math.floor(pct)
  return (
    <span
      title={`Better than ${num(pct, 0)}% of ${num(cohort, 0)} qualified quarterback ${unit}s, measured the same way.`}
      className="whitespace-nowrap"
    >
      <span className={rank >= 90 ? 'font-semibold' : undefined}>{text}</span>
      <span className="ml-1.5 inline-block w-[2.4em] text-left text-[11px] text-ink-3">{rank >= 100 ? 'best' : ordinal(rank)}</span>
    </span>
  )
}

function SeasonTable({ data, gsisId }: { data: Data; gsisId: string }) {
  const rows: TableRow[] = data.rows ?? []
  const unit = data.cohort?.unit ?? 'season'
  const final = data.games === 'final'
  const sizeOf = (metric: Metric) => data.cohort?.scale.find((s) => s.metric === metric)?.n ?? 0
  const qbrScale = data.cohort?.scale.find((s) => s.metric === 'qbr')

  const total: TableRow | undefined = data.total
    ? {
        ...data.total,
        season: 0,
        team: null,
        in_progress: false,
        qbr: null,
        percentiles: {},
        in_cohort: false,
        low_sample: false,
        total: true,
      }
    : undefined

  const columns: Column<TableRow>[] = [
    {
      id: 'season',
      header: 'Season',
      width: '6.5rem',
      sortValue: (row) => row.season,
      render: (row) =>
        row.total ? (
          <span className="font-medium">{`${plural(data.total?.seasons ?? 0, 'season')}`}</span>
        ) : (
          <span>
            {row.season}
            {row.in_progress ? <SoFar season={row.season} /> : null}
          </span>
        ),
    },
    {
      id: 'team',
      header: 'Team',
      render: (row) => (row.team ? <TeamLink abbr={row.team} /> : null),
    },
    ...(final
      ? [
          {
            id: 'game',
            header: 'Game',
            render: (row: TableRow) =>
              row.game ? (
                <Link to={row.game.game_href} className="whitespace-nowrap">
                  {`${row.game.round ?? ''} ${row.game.home_away === 'home' ? 'vs' : 'at'} ${row.game.opponent ?? ''}`}
                  {row.game.result ? (
                    <span className="ml-1.5 text-ink-2">{`${row.game.result} ${row.game.team_score}–${row.game.opp_score}`}</span>
                  ) : null}
                </Link>
              ) : null,
          } satisfies Column<TableRow>,
        ]
      : []),
    {
      id: 'qbr',
      header: 'QBR',
      help: "ESPN's Total QBR, 0–100, for every play. ESPN's own figure: it cannot be filtered by win probability, and already discounts garbage time.",
      align: 'right',
      sortValue: (row) => row.qbr ?? null,
      render: (row) =>
        row.total ? (
          <span className="text-ink-3">—</span>
        ) : (
          <Ranked metric="qbr" value={row.qbr} row={row} unit={unit} cohort={qbrScale?.n ?? 0} />
        ),
    },
    {
      id: 'epa_per_play',
      header: 'EPA/play',
      help: 'Expected points added per quarterback play (dropbacks and his own runs), inside the window.',
      align: 'right',
      sortValue: (row) => row.epa_per_play ?? null,
      render: (row) => (
        <Ranked metric="epa_per_play" value={row.epa_per_play} row={row} unit={unit} cohort={sizeOf('epa_per_play')} />
      ),
    },
    {
      id: 'epa',
      header: 'EPA',
      help: 'Total expected points added on those plays.',
      align: 'right',
      sortValue: (row) => row.epa ?? null,
      render: (row) => signed(row.epa, 1),
    },
    {
      id: 'passer_rating',
      header: 'Rating',
      help: "The NFL's passer rating, computed from the attempts inside the window. It ignores sacks and fumbles.",
      align: 'right',
      sortValue: (row) => row.passer_rating ?? null,
      render: (row) => (
        <Ranked metric="passer_rating" value={row.passer_rating} row={row} unit={unit} cohort={sizeOf('passer_rating')} />
      ),
    },
    {
      id: 'touchdowns',
      header: 'TD',
      align: 'right',
      sortValue: (row) => row.touchdowns,
      render: (row) => num(row.touchdowns, 0),
    },
    {
      id: 'interceptions',
      header: 'INT',
      align: 'right',
      sortValue: (row) => row.interceptions,
      render: (row) => num(row.interceptions, 0),
    },
    {
      id: 'td_int',
      header: 'TD:INT',
      help: 'Touchdowns per interception. With no interception there is no ratio; it ranks above every ratio.',
      align: 'right',
      sortValue: (row) => row.td_int ?? (row.interceptions === 0 && row.touchdowns > 0 ? Infinity : null),
      render: (row) => (
        <Ranked
          metric="td_int"
          value={row.td_int}
          row={row}
          unit={unit}
          cohort={sizeOf('td_int')}
          noInt={row.interceptions === 0 && row.touchdowns > 0}
        />
      ),
    },
    {
      id: 'plays',
      header: 'Plays',
      help: 'Quarterback plays inside the window, of all his plays.',
      align: 'right',
      sortValue: (row) => row.plays,
      render: (row) => (
        <span className={row.low_sample ? 'text-ink-3' : undefined} title={row.low_sample ? `Under ${data.cohort?.min_window_plays} plays in this window: shown, not ranked.` : undefined}>
          {num(row.plays, 0)}
          {data.filtered ? <span className="ml-1 text-[11px] text-ink-3">{`of ${num(row.plays_all, 0)}`}</span> : null}
        </span>
      ),
    },
    {
      id: 'attempts',
      header: 'Att',
      align: 'right',
      optional: true,
      sortValue: (row) => row.attempts,
      render: (row) => num(row.attempts, 0),
    },
    {
      id: 'completions',
      header: 'Cmp',
      align: 'right',
      optional: true,
      sortValue: (row) => row.completions,
      render: (row) => num(row.completions, 0),
    },
    {
      id: 'yards',
      header: 'Yds',
      align: 'right',
      optional: true,
      sortValue: (row) => row.yards,
      render: (row) => num(row.yards, 0),
    },
    {
      id: 'sacks',
      header: 'Sk',
      align: 'right',
      optional: true,
      sortValue: (row) => row.sacks,
      render: (row) => num(row.sacks, 0),
    },
  ]

  const notes = [
    data.filtered ? data.qbr_note : null,
    rows.some((r) => r.low_sample)
      ? `Rows with fewer than ${data.cohort?.min_window_plays} plays in the window are shown but not ranked.`
      : null,
    rows.some((r) => !r.in_cohort)
      ? 'Rows below the volume bar are shown without a percentile.'
      : null,
  ].filter(Boolean)

  return (
    <DataTable
      rows={rows}
      columns={columns}
      rowKey={(row) => (row.game?.game_id ?? String(row.season))}
      initialSort={{ id: 'season', desc: false }}
      footRow={rows.length > 1 ? total : undefined}
      emptyMessage="No season in this scope."
      caption={
        <>
          <span className="block">
            {data.method_note}
            <ComputedByUs
              formula="Counts summed over the plays inside the window; EPA per play, passer rating and TD:INT recomputed from the sums; percentiles against qualified quarterbacks in the same window"
              anchor="win-probability"
            />
          </span>
          {notes.map((note) => (
            <span key={note} className="block">
              {note}
            </span>
          ))}
          {qbrScale?.first_season ? (
            <EraBadge from={qbrScale.first_season} note="QBR, from ESPN" className="mt-1" />
          ) : null}
        </>
      }
      onExport={(visible, sorted) =>
        downloadCsv(`win-probability-${data.games}-${data.lo}-${data.hi}-${gsisId}.csv`, visible, sorted, (row, column) => {
          switch (column.id) {
            case 'season':
              return row.season
            case 'team':
              return row.team ?? null
            case 'game':
              return row.game ? `${row.game.round} ${row.game.home_away === 'home' ? 'vs' : 'at'} ${row.game.opponent}` : null
            default: {
              const value = (row as unknown as Record<string, unknown>)[column.id]
              return typeof value === 'number' ? value : null
            }
          }
        })
      }
    />
  )
}
