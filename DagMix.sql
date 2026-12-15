-- PlaylistName:DagMix
-- PlaylistGroups:Mixen
-- PlaylistCategory:songs
-- PlaylistUseCache: 1
-- PlaylistTrackOrder:ordered
--
-- DagMix v3
-- Uses the LMS schema exposed to DynamicPlaylists4 on this PiCore install.
-- LMS keeps rating/playcount/lastplayed in persist.db, but exposes
-- tracks_persistent on the active SQLite connection used by playlist SQL.
-- DagMix does not rely on PlaylistTrackMinDuration or PlaylistLimit token
-- replacement, because this LMS/DPL combination does not replace them
-- reliably inside the main query.
-- Uses TEMPO only to exclude tracks tagged as Very Fast.
--
-- Sinterklaas schedule (local LMS time):
-- Dec 5 only: 20% Sinterklaas during the day (AvondMix uses 50%)
-- All other days: 0% Sinterklaas
--
-- Christmas schedule (local LMS time):
-- Dec 5     : 0% Christmas (Sinterklaas only; never mix the two)
-- Dec 1-4   : 15% Christmas
-- Dec 6-8   : 20% Christmas
-- Dec 9-11  : 30% Christmas
-- Dec 12-14 : 40% Christmas
-- Dec 15-20 : 50% Christmas
-- Dec 21-24 : 70% Christmas
-- Dec 25-26 : 100% Christmas
-- Dec 27-Nov 30: 0% Christmas
--
-- New Year schedule (local LMS time, genre NewYear):
-- Jan 1     : 10% own pool -> roughly one New Year song per hour
-- other days: 0%
-- A track that is tagged both NewYear and Kerst follows the Christmas rules
-- above and is never blocked by the New Year rule.
-- Of the New Year tracks only the one that played longest ago is eligible, so
-- two songs alternate instead of landing in the same batch; between two New
-- Year songs there is always at least 30 minutes (newyear_gap_seconds).
-- The engine additionally keeps at most one New Year song in the queue at a
-- time (see genre_rules in the playlist engine config).
--
-- Normal mix target:
-- Hits 35.0%, Other 65.0%
-- Oldies, Party and Fout are no longer explicit target buckets here.
-- They can still occur naturally through rating weight, with extra cooldowns
-- for Oldies and Fout to avoid over-rotation.
--
-- Waarderingsmodel (zie WAARDERING_POOLS.md):
-- de rating bepaalt de speelfrequentie, niet hoe leuk een nummer gevonden
-- wordt. Binnen een categorie geldt tabel A "hits voorop":
--   5,0* speelt duidelijk het vaakst, daarna 4,5*, daarna 4,0* (de hits van
--   nu, samen meestal zo'n 50 nummers), dan 3,5* (ex-hits), dan de grote
--   3,0*-bulk, dan 2,5* (overdag laag) en tot slot 2,0* als verrassing.
-- De categorieverdeling hierboven houdt de hits ook als groep op 35% van de
-- selecties, hoe hard de 2,5*- en 3,0*-pools ook groeien.
--
-- IMPORTANT:
-- Custom Skip primary filter switching is intentional here.
-- Keep the normal defaultfilterset.cs.xml with Kerst 100%.
-- Create dagmix.cs.xml (lowercase, exactly as that filename) with the
-- same exclusions EXCEPT Kerst and Sinterklaas.
-- The playlist switches to dagmix.cs.xml while active and restores
-- defaultfilterset.cs.xml when it stops.
-- PlaylistStartAction1:cli:customskip setfilter dagmix.cs.xml
-- PlaylistStopAction1:cli:customskip setfilter defaultfilterset.cs.xml

with
settings as (
    select
        case
            when strftime('%m-%d', 'now', 'localtime') = '12-05' then 0.20
            else 0.00
        end as sinterklaas_share,
        case
            -- Dec 5: Sinterklaas only, keep Christmas completely out.
            when strftime('%m-%d', 'now', 'localtime') = '12-05' then 0.00
            -- Kleinere stappen: 15 -> 20 -> 30 -> 40 -> 50 -> 70 -> 100%.
            -- Voor 21 december nooit boven de 50%, daarna 70%, en 100% op 25 en 26 dec.
            when strftime('%m-%d', 'now', 'localtime') between '12-01' and '12-04' then 0.15
            when strftime('%m-%d', 'now', 'localtime') between '12-06' and '12-08' then 0.20
            when strftime('%m-%d', 'now', 'localtime') between '12-09' and '12-11' then 0.30
            when strftime('%m-%d', 'now', 'localtime') between '12-12' and '12-14' then 0.40
            when strftime('%m-%d', 'now', 'localtime') between '12-15' and '12-20' then 0.50
            when strftime('%m-%d', 'now', 'localtime') between '12-21' and '12-24' then 0.70
            when strftime('%m-%d', 'now', 'localtime') between '12-25' and '12-26' then 1.00
            else 0.00
        end as christmas_share,
        -- Nieuwjaar: alleen op 1 januari, en dan als eigen pool. 10% van de
        -- selecties is bij ~14 nummers per uur ongeveer 1 nummer per uur.
        -- newyear_gap_seconds is de harde minimumafstand tussen twee
        -- Nieuwjaarsnummers.
        case
            when strftime('%m-%d', 'now', 'localtime') = '01-01' then 0.10
            else 0.00
        end as newyear_share,
        1800 as newyear_gap_seconds,
        -- Sinterklaas: normaal mag een nummer maar één keer per 24 uur langs.
        -- Op 5 december zijn er maar 19 nummers en speelt het genre een groot
        -- deel van de avond, dus daar is de afstand 90 minuten zodat ze terug
        -- mogen komen in plaats van na een paar uur op te zijn.
        case
            when strftime('%m-%d', 'now', 'localtime') = '12-05' then 5400
            else 86400
        end as sinterklaas_gap_seconds
),
genre_flags as (
    select
        gt.track,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',kerst,') > 0 then 1 else 0 end) as is_christmas,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',sinterklaas,') > 0 then 1 else 0 end) as is_sinterklaas,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',newyear,') > 0 then 1 else 0 end) as is_newyear,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',lounge,') > 0 then 1 else 0 end) as is_lounge,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',hits,') > 0 then 1 else 0 end) as is_hit,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',oldies,') > 0 then 1 else 0 end) as is_oldies,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',party,') > 0 then 1 else 0 end) as is_party,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',fout,') > 0 then 1 else 0 end) as is_fout,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',live,') > 0 then 1 else 0 end) as is_live,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',karaoke,') > 0 then 1 else 0 end) as is_karaoke,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',kinderliedjes,') > 0 then 1 else 0 end) as is_kinderliedjes,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',kindermuziek,') > 0 then 1 else 0 end) as is_kindermuziek,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',live,') > 0 then 1 else 0 end)
        + max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',karaoke,') > 0 then 1 else 0 end)
        + max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',kinderliedjes,') > 0 then 1 else 0 end)
        + max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',kindermuziek,') > 0 then 1 else 0 end) as is_permanent_exclusion
    from genre_track gt
    join genres g on g.id = gt.genre
    group by gt.track
),
-- Nieuwjaarsrotatie. Van alle nummers met het genre NewYear mag er per
-- selectie maar eentje meedoen: degene die het langst geleden speelde (nooit
-- gespeeld telt als het langst geleden, daarna op id). Zo wisselen twee
-- Nieuwjaarsnummers elkaar af in plaats van samen in dezelfde batch te
-- belanden, en pakt hij automatisch de volgende zodra er meer nummers
-- bijkomen.
newyear_tracks as (
    select
        t.id,
        coalesce(tp.lastPlayed, 0) as last_played
    from tracks t
    join genre_flags gf on gf.track = t.id
    left join tracks_persistent tp on tp.urlmd5 = t.urlmd5
    where coalesce(gf.is_newyear, 0) = 1
),
tempo_flags as (
    select
        track,
        max(
            case
                when lower(attr) = 'tempo' and lower(value) = 'very fast' then 1
                else 0
            end
        ) as is_very_fast
    from customtagimporter_track_attributes
    group by track
),
base_eligible as (
    select
        t.id,
        coalesce(pa.name, '') as primary_artist,
        tp.lastPlayed as last_played,
        coalesce(tp.rating, 0) as rating,
        coalesce(tp.playCount, 0) as play_count,
        s.sinterklaas_share,
        s.christmas_share,
        s.newyear_share,
        s.newyear_gap_seconds,
        s.sinterklaas_gap_seconds,
        case
            when coalesce(gf.is_sinterklaas, 0) = 1 then 1
            else 0
        end as is_sinterklaas,
        coalesce(gf.is_christmas, 0) as is_christmas,
        coalesce(gf.is_newyear, 0) as is_newyear,
        coalesce(gf.is_oldies, 0) as is_oldies,
        coalesce(gf.is_fout, 0) as is_fout,
        case
            -- Nieuwjaar is op 1 januari een eigen pool. Buiten die dag komt
            -- een NewYear-nummer hier niet eens (zie het where-blok), tenzij
            -- het ook Kerst is; dan volgt het de kerstregels.
            when coalesce(gf.is_newyear, 0) = 1 and s.newyear_share > 0 then 'NewYear'
            when coalesce(gf.is_sinterklaas, 0) = 1 and s.sinterklaas_share > 0 then 'Sinterklaas'
            when coalesce(gf.is_christmas, 0) = 1 and s.christmas_share > 0 then 'Christmas'
            -- De hits-pool is rating-gedreven: alles vanaf 4,0* hoort bij de hits
            -- van dit moment, ook als het niet het genre Hits heeft. Zo blijft het
            -- kloppen wanneer er opnieuw beoordeeld wordt.
            when coalesce(gf.is_hit, 0) = 1 or coalesce(tp.rating, 0) >= 80 then 'Hits'
            else 'Other'
        end as category,
        -- WAARDERING = SPEELFREQUENTIE (zie WAARDERING_POOLS.md, tabel A "hits voorop")
        -- De rating zegt niet hoe leuk een nummer is, maar hoe vaak het langs mag
        -- komen. De sprongen tussen de pools zijn bewust groot:
        --   5,0* = 4.00  de hits van nu, duidelijk het vaakst
        --   4,5* = 2.20
        --   4,0* = 1.25
        --   3,5* = 0.60  ex-hits: vaker dan de bulk, maar geen hit meer
        --   3,0* = 0.35  best of the rest (grootste pool, groeit door)
        --   2,5* = 0.12  oldies/rustig, overdag bewust laag
        --   2,0* = 0.04  sporadische verrassing
        case
            when coalesce(tp.rating, 0) >= 100 then 4.00
            when coalesce(tp.rating, 0) >= 90  then 2.20
            when coalesce(tp.rating, 0) >= 80  then 1.25
            when coalesce(tp.rating, 0) >= 70  then 0.60
            when coalesce(tp.rating, 0) >= 60  then 0.35
            when coalesce(tp.rating, 0) >= 50  then 0.12
            when coalesce(tp.rating, 0) >= 40  then 0.04
            else 0.05
        end as rating_weight,
        -- Minimale tijd tussen twee draaibeurten, per waarderingspool. De hits
        -- mogen snel terugkomen, de bulk heeft een lange adempauze.
        case
            when coalesce(tp.rating, 0) >= 100 then 10800
            when coalesce(tp.rating, 0) >= 90  then 18000
            when coalesce(tp.rating, 0) >= 80  then 28800
            when coalesce(tp.rating, 0) >= 70  then 432000
            when coalesce(tp.rating, 0) >= 60  then 86400
            when coalesce(tp.rating, 0) >= 50  then 691200
            else 1814400
        end as tier_cooldown,
        case
            when coalesce(tp.playCount, 0) = 0 then 1.30
            when coalesce(tp.playCount, 0) <= 5 then 1.15
            when coalesce(tp.playCount, 0) <= 20 then 1.00
            when coalesce(tp.playCount, 0) <= 50 then 0.92
            when coalesce(tp.playCount, 0) <= 100 then 0.84
            else 0.75
        end as play_count_weight
    from tracks t
    left join tracks_persistent tp on tp.urlmd5 = t.urlmd5
    left join contributors pa on pa.id = t.primary_artist
    left join genre_flags gf on gf.track = t.id
    left join tempo_flags tf on tf.track = t.id
    left join dynamicplaylist_history dph on dph.id = t.id and dph.client = 'PlaylistPlayer'
    cross join settings s
    where
        t.audio = 1
        and t.secs >= 90

        -- Automatic playback requires a stored rating of at least 2 stars.
        -- Exception: on Sinterklaas day the Sinterklaas tracks are allowed even
        -- though all 19 of them are unrated. Without this the Sinterklaas
        -- schedule would never produce a single track.
        and (
            tp.rating >= 40
            or (s.sinterklaas_share > 0 and coalesce(gf.is_sinterklaas, 0) = 1)
        )

        -- HITS WINT: een nummer met het genre Hits speelt altijd mee, ook als
        -- het daarnaast een genre heeft dat hier normaal geweigerd wordt
        -- (Kerst, Sinterklaas, NewYear, Lounge, Live, Karaoke, ...). Daarom
        -- staat bij elke genre-uitsluiting hieronder "or is_hit = 1".
        -- De rating- en temporegels blijven wel gelden: dit gaat alleen over
        -- genres, niet over kwaliteit of tempo.
        and (coalesce(gf.is_lounge, 0) = 0 or coalesce(gf.is_hit, 0) = 1)

        and (coalesce(gf.is_permanent_exclusion, 0) = 0 or coalesce(gf.is_hit, 0) = 1)

        -- DagMix should never auto-pick tracks explicitly tagged as Very Fast.
        and coalesce(tf.is_very_fast, 0) = 0

        -- Avoid repeating tracks already added to the active DagMix session.
        and dph.id is null

        -- Kerst is only eligible during the Christmas schedule.
        and (
            s.christmas_share > 0
            or coalesce(gf.is_christmas, 0) = 0
            -- Een nummer met Kerst en NewYear erop mag op nieuwjaarsdag mee.
            or (s.newyear_share > 0 and coalesce(gf.is_newyear, 0) = 1)
            or coalesce(gf.is_hit, 0) = 1
        )

        -- Sinterklaas is only eligible on Dec 5.
        and (
            s.sinterklaas_share > 0
            or coalesce(gf.is_sinterklaas, 0) = 0
            or coalesce(gf.is_hit, 0) = 1
        )

        -- Nieuwjaarsmuziek (genre NewYear) alleen op 1 januari. Heeft een
        -- nummer daarnaast ook Kerst, dan volgt het de kerstregels hierboven
        -- en wordt het dus niet geweerd. Van de overige Nieuwjaarsnummers mag
        -- alleen degene die het langst niet speelde mee (rotatie).
        and (
            coalesce(gf.is_newyear, 0) = 0
            or coalesce(gf.is_hit, 0) = 1
            or (coalesce(gf.is_christmas, 0) = 1 and s.christmas_share > 0)
            or (
                s.newyear_share > 0
                and not exists (
                    select 1
                    from newyear_tracks nt
                    where nt.id <> t.id
                      and (
                          nt.last_played < coalesce(tp.lastPlayed, 0)
                          or (nt.last_played = coalesce(tp.lastPlayed, 0) and nt.id < t.id)
                      )
                )
                -- en de vorige Nieuwjaarsplaat moet lang genoeg geleden zijn,
                -- zodat twee nummers niet vlak na elkaar komen.
                and not exists (
                    select 1
                    from newyear_tracks nt
                    where nt.last_played > cast(strftime('%s', 'now') as integer) - s.newyear_gap_seconds
                )
            )
        )

),
eligible as (
    select
        *,
        rating_weight * play_count_weight as selection_weight
    from base_eligible
    where
        case
            -- Nieuwjaar: vangnet van een half uur; de rotatie en de
            -- minimumafstand in het where-blok doen het echte werk.
            when is_newyear = 1 and newyear_share > 0 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - newyear_gap_seconds)
            when is_sinterklaas = 1 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - sinterklaas_gap_seconds)
            when is_christmas = 1 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - tier_cooldown)
            -- Fout mag sporadisch terugkomen, MAAR een fout nummer dat (bijna)
            -- een hit is, gedraagt zich als een hit: die mag overdag gewoon
            -- langskomen. Alleen in de avondmix blijven fout nummers buiten beeld.
            when is_fout = 1 and rating < 80 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - 1814400)
            -- Oldies overdag bewust rustig: in de avondmix komen ze juist vaker.
            when is_oldies = 1 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - 1209600)
            else last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - tier_cooldown)
        end
),
eligible_pool as (
    select *
    from eligible

    union all

    select
        *,
        rating_weight * play_count_weight as selection_weight
    from base_eligible
    where not exists (select 1 from eligible)
),
category_totals as (
    select
        category,
        sum(selection_weight) as total_selection_weight
    from eligible_pool
    group by category
),
category_targets as (
    select
        ct.category,
        ct.total_selection_weight,
        case ct.category
            when 'Sinterklaas' then s.sinterklaas_share
            when 'Christmas'   then s.christmas_share
            when 'NewYear'     then s.newyear_share
            when 'Hits'        then max(0.0, 1.0 - s.sinterklaas_share - s.christmas_share - s.newyear_share) * 0.350
            else                    max(0.0, 1.0 - s.sinterklaas_share - s.christmas_share - s.newyear_share) * 0.650
        end as target_share
    from category_totals ct
    cross join settings s
),
share_context as (
    select
        coalesce(sum(target_share), 0.0) as active_target_share
    from category_targets
),
weighted as (
    select
        e.*,
        case
            when sc.active_target_share > 0 then ct.target_share / sc.active_target_share
            when e.category = 'NewYear' then 0.100
            when e.category = 'Hits'   then 0.350
            else                            0.650
        end as category_share,
        ct.total_selection_weight
    from eligible_pool e
    join category_targets ct on ct.category = e.category
    cross join share_context sc
),
scored as (
    select
        id,
        primary_artist,
        (
            (((random() & 9223372036854775807) + 1.0) / 9223372036854775808.0)
            / nullif(category_share * selection_weight / nullif(total_selection_weight, 0), 0)
        ) as selection_score
    from weighted
    where category_share > 0
)
select
    id,
    primary_artist
from scored
where selection_score is not null
order by selection_score;
