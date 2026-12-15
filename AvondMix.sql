-- PlaylistName:AvondMix
-- PlaylistGroups:Mixen
-- PlaylistCategory:songs
-- PlaylistUseCache: 1
-- PlaylistTrackOrder:ordered
--
-- AvondMix
-- Rustiger profiel voor de avond.
--
-- Sinterklaas schedule (local LMS time):
-- Dec 5 only: 50% Sinterklaas in the evening (DagMix uses 20% during the day)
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
-- A track tagged both NewYear and Kerst follows the Christmas rules above and
-- is never blocked by the New Year rule. Of the New Year tracks only the one
-- that played longest ago is eligible, so they alternate instead of landing in
-- the same batch; between two New Year songs there is always at least 30
-- minutes (newyear_gap_seconds). The engine keeps at most one New Year song in
-- the queue (see genre_rules in the playlist engine config).
--
-- Normal mix target:
-- Hits 6.0%, Oldies 18.0%, Other 76.0%
--
-- Waarderingsmodel (zie WAARDERING_POOLS.md, tabel B "avond/rustig"):
-- ook 's avonds bepaalt de rating de speelfrequentie en speelt een hogere
-- rating vaker, maar de sprongen zijn kleiner dan overdag. Daardoor komt de
-- 2,5*-pool (vooral oldies) in de avond duidelijk vaker langs dan overdag,
-- zonder dat die de hits inhaalt.
--   5,0* = 3.00   4,5* = 1.70   4,0* = 1.00   3,5* = 0.70
--   3,0* = 0.55   2,5* = 0.30   2,0* = 0.08
--
-- Additional AvondMix rules:
-- - no Party tracks
-- - no Fout tracks
-- - avoid TEMPO Fast and Very Fast when the TEMPO tag is present
-- - use BPM as a fallback tempo hint when TEMPO is missing
-- - prefer Slow and lower BPM tracks in the evening
--
-- Genre-diversiteit (rem op Spaans en Nederlandstalig):
-- De rating bepaalt hoe vaak een nummer langskomt, maar zegt niets over hoe
-- vaak een hele groep achter elkaar mag komen. Spaans en Nederlandstalig zijn
-- twee grote groepen met veel oudere klassiekers; zonder rem kan daar zomaar
-- een reeks van vijf uit komen. Daarom een zachte, zelfherstellende rem:
-- hoe meer nummers uit die groep er in het laatste uur langskwamen, hoe lager
-- het gewicht van alle nummers uit die groep. Speelde er niets uit de groep,
-- dan is het gewicht normaal en kan er dus ook gewoon een klassieker
-- voorbijkomen. Niets wordt geforceerd en niets wordt hard uitgesloten.
-- De tellers staan in 'recent_genre_pressure', de vensterduur en de sterkte
-- per groep in 'settings'. Zie WAARDERING_POOLS.md, paragraaf 11.

with
settings as (
    select
        case
            when strftime('%m-%d', 'now', 'localtime') = '12-05' then 0.50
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
        -- Nieuwjaar: alleen op 1 januari, als eigen pool. In de avond zijn de
        -- nummers langer, dus 10% is hier ongeveer 1 nummer per uur.
        -- newyear_gap_seconds is de harde minimumafstand tussen twee
        -- Nieuwjaarsnummers.
        case
            when strftime('%m-%d', 'now', 'localtime') = '01-01' then 0.10
            else 0.00
        end as newyear_share,
        1800 as newyear_gap_seconds,
        -- Sinterklaas: normaal één keer per 24 uur, maar op 5 december zijn er
        -- maar 19 nummers en is het aandeel 's avonds 50%; met een afstand van
        -- 90 minuten mogen ze terugkomen in plaats van na een paar uur op te zijn.
        case
            when strftime('%m-%d', 'now', 'localtime') = '12-05' then 5400
            else 86400
        end as sinterklaas_gap_seconds,
        -- Genre-rem: hoe ver terugkijken, en hoe zwaar de rem per groep weegt.
        -- Een langere periode = rustiger correctie; een hogere sterkte = de
        -- groep zakt sneller weg na een paar nummers.
        3600 as genre_window_seconds,
        1.00 as spaans_guard,
        0.70 as nederlandstalig_guard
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
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',spaans,') > 0 then 1 else 0 end) as is_spaans,
        max(case when instr(',' || replace(lower(g.name), ' ', '') || ',', ',nederlandstalig,') > 0 then 1 else 0 end) as is_nederlandstalig,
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
-- Hoeveel nummers uit de twee grote groepen speelden er recent? Alleen
-- daadwerkelijk gespeelde nummers tellen (tracks_persistent.lastPlayed),
-- dus de rem reageert op wat er echt langskwam, niet op wat er in de
-- wachtrij staat. Dit levert per groep een deler op waar het gewicht door
-- gedeeld wordt: 1.0 = niets recent, hoger = er speelden er al een paar.
-- Zie guarded_weight in 'weighted'.
recent_genre_pressure as (
    select
        1.0 + s.spaans_guard * coalesce(sum(case when gf.is_spaans = 1 then 1 else 0 end), 0) as spaans_divisor,
        1.0 + s.nederlandstalig_guard * coalesce(sum(case when gf.is_nederlandstalig = 1 then 1 else 0 end), 0) as nederlandstalig_divisor
    from tracks t
    join tracks_persistent tp on tp.urlmd5 = t.urlmd5
    join genre_flags gf on gf.track = t.id
    cross join settings s
    where
        t.audio = 1
        and tp.lastPlayed is not null
        and tp.lastPlayed >= cast(strftime('%s', 'now') as integer) - s.genre_window_seconds
),
tempo_flags as (
    select
        cta.track,
        max(case when lower(trim(cta.value)) = 'very slow' then 1 else 0 end) as is_very_slow,
        max(case when lower(trim(cta.value)) = 'slow' then 1 else 0 end) as is_slow,
        max(case when lower(trim(cta.value)) = 'moderate' then 1 else 0 end) as is_moderate,
        max(case when lower(trim(cta.value)) = 'fast' then 1 else 0 end) as is_fast,
        max(case when lower(trim(cta.value)) = 'very fast' then 1 else 0 end) as is_very_fast
    from customtagimporter_track_attributes cta
    where lower(cta.attr) = 'tempo'
    group by cta.track
),
base_eligible as (
    select
        t.id,
        coalesce(pa.name, '') as primary_artist,
        tp.lastPlayed as last_played,
        coalesce(tp.rating, 0) as rating,
        coalesce(tp.playCount, 0) as play_count,
        coalesce(t.bpm, 0) as bpm,
        s.sinterklaas_share,
        s.christmas_share,
        s.newyear_share,
        s.newyear_gap_seconds,
        s.sinterklaas_gap_seconds,
        case
            when coalesce(tf.is_slow, 0) = 1 then 'Slow'
            when coalesce(tf.is_very_slow, 0) = 1 then 'Very Slow'
            when coalesce(tf.is_moderate, 0) = 1 then 'Moderate'
            when coalesce(tf.is_fast, 0) = 1 then 'Fast'
            when coalesce(tf.is_very_fast, 0) = 1 then 'Very Fast'
            else ''
        end as tempo_bucket,
        case
            when coalesce(tf.is_slow, 0) = 1 or coalesce(tf.is_very_slow, 0) = 1 or coalesce(tf.is_moderate, 0) = 1 or coalesce(tf.is_fast, 0) = 1 or coalesce(tf.is_very_fast, 0) = 1 then 'TEMPO'
            when coalesce(t.bpm, 0) > 0 then 'BPM'
            else ''
        end as tempo_source,
        case
            when coalesce(gf.is_sinterklaas, 0) = 1 then 1
            else 0
        end as is_sinterklaas,
        coalesce(gf.is_christmas, 0) as is_christmas,
        coalesce(gf.is_newyear, 0) as is_newyear,
        coalesce(gf.is_spaans, 0) as is_spaans,
        coalesce(gf.is_nederlandstalig, 0) as is_nederlandstalig,
        case
            -- Nieuwjaar is op 1 januari een eigen pool. Buiten die dag komt
            -- een NewYear-nummer hier niet eens (zie het where-blok), tenzij
            -- het ook Kerst is; dan volgt het de kerstregels.
            when coalesce(gf.is_newyear, 0) = 1 and s.newyear_share > 0 then 'NewYear'
            when coalesce(gf.is_sinterklaas, 0) = 1 and s.sinterklaas_share > 0 then 'Sinterklaas'
            when coalesce(gf.is_christmas, 0) = 1 and s.christmas_share > 0 then 'Christmas'
            -- Hits-pool is rating-gedreven (vanaf 4,0*), niet alleen genre.
            when coalesce(gf.is_hit, 0) = 1 or coalesce(tp.rating, 0) >= 80 then 'Hits'
            when coalesce(gf.is_oldies, 0) = 1 then 'Oldies'
            else 'Other'
        end as category,
        -- WAARDERING = SPEELFREQUENTIE (zie WAARDERING_POOLS.md, tabel B "avond/rustig")
        case
            when coalesce(tp.rating, 0) >= 100 then 3.00
            when coalesce(tp.rating, 0) >= 90  then 1.70
            when coalesce(tp.rating, 0) >= 80  then 1.00
            when coalesce(tp.rating, 0) >= 70  then 0.70
            when coalesce(tp.rating, 0) >= 60  then 0.55
            when coalesce(tp.rating, 0) >= 50  then 0.30
            when coalesce(tp.rating, 0) >= 40  then 0.08
            else 0.05
        end as rating_weight,
        -- Adempauze per pool. In de avond mogen 2,5*-nummers (oldies) gewoon
        -- dezelfde dag terugkomen, overdag is dat bewust veel langer.
        case
            when coalesce(tp.rating, 0) >= 100 then 10800
            when coalesce(tp.rating, 0) >= 90  then 18000
            when coalesce(tp.rating, 0) >= 80  then 28800
            when coalesce(tp.rating, 0) >= 70  then 432000
            when coalesce(tp.rating, 0) >= 60  then 86400
            when coalesce(tp.rating, 0) >= 50  then 86400
            else 1814400
        end as tier_cooldown,
        case
            when coalesce(tp.playCount, 0) = 0 then 1.30
            when coalesce(tp.playCount, 0) <= 5 then 1.15
            when coalesce(tp.playCount, 0) <= 20 then 1.00
            when coalesce(tp.playCount, 0) <= 50 then 0.92
            when coalesce(tp.playCount, 0) <= 100 then 0.84
            else 0.75
        end as play_count_weight,
        case
            when coalesce(tf.is_slow, 0) = 1 then 2.40
            when coalesce(tf.is_very_slow, 0) = 1 then 1.10
            when coalesce(tf.is_moderate, 0) = 1 then 0.70
            when coalesce(tf.is_fast, 0) = 1 then 0.08
            when coalesce(tf.is_very_fast, 0) = 1 then 0.03
            when coalesce(t.bpm, 0) between 1 and 84 then 1.70
            when coalesce(t.bpm, 0) between 85 and 99 then 1.35
            when coalesce(t.bpm, 0) between 100 and 112 then 0.95
            when coalesce(t.bpm, 0) between 113 and 124 then 0.55
            when coalesce(t.bpm, 0) >= 125 then 0.18
            else 0.85
        end as tempo_weight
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

        -- Minimum 2 stars, except on Sinterklaas day: those tracks are all
        -- unrated and would otherwise never make it into the mix.
        and (
            tp.rating >= 40
            or (s.sinterklaas_share > 0 and coalesce(gf.is_sinterklaas, 0) = 1)
        )
        -- HITS WINT: een nummer met het genre Hits speelt altijd mee, ook als
        -- het daarnaast een genre heeft dat hier normaal geweigerd wordt
        -- (Kerst, Sinterklaas, NewYear, Lounge, Party, Fout, Live, Karaoke,
        -- ...). Daarom staat bij elke genre-uitsluiting "or is_hit = 1".
        -- De rating- en temporegels blijven wel gelden: dit gaat alleen over
        -- genres, niet over kwaliteit of tempo.
        and (coalesce(gf.is_lounge, 0) = 0 or coalesce(gf.is_hit, 0) = 1)

        and (coalesce(gf.is_permanent_exclusion, 0) = 0 or coalesce(gf.is_hit, 0) = 1)
        and dph.id is null
        and (coalesce(gf.is_party, 0) = 0 or coalesce(gf.is_hit, 0) = 1)
        and (coalesce(gf.is_fout, 0) = 0 or coalesce(gf.is_hit, 0) = 1)
        -- Tempo: in de avond geen snelle nummers. Sinterklaas is de
        -- uitzondering op 5 december (sinterklaas_share > 0): die nummers
        -- hebben geen TEMPO-tag maar wel een hoge BPM, en op pakjesavond
        -- moeten ze gewoon mee kunnen doen. Zonder deze uitzondering bleven
        -- er 's avonds maar 9 van de 19 over.
        and (
            not (coalesce(tf.is_fast, 0) = 1 or coalesce(tf.is_very_fast, 0) = 1)
            or (s.sinterklaas_share > 0 and coalesce(gf.is_sinterklaas, 0) = 1)
        )
        and (
            not (
                coalesce(tf.is_slow, 0) = 0
                and coalesce(tf.is_very_slow, 0) = 0
                and coalesce(tf.is_moderate, 0) = 0
                and coalesce(tf.is_fast, 0) = 0
                and coalesce(tf.is_very_fast, 0) = 0
                and coalesce(t.bpm, 0) >= 135
            )
            or (s.sinterklaas_share > 0 and coalesce(gf.is_sinterklaas, 0) = 1)
        )
        and (
            s.christmas_share > 0
            or coalesce(gf.is_christmas, 0) = 0
            -- Een nummer met Kerst en NewYear erop mag op nieuwjaarsdag mee.
            or (s.newyear_share > 0 and coalesce(gf.is_newyear, 0) = 1)
            or coalesce(gf.is_hit, 0) = 1
        )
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
        rating_weight * play_count_weight * tempo_weight as selection_weight
    from base_eligible
    where
        case
            -- Nieuwjaar: vangnet van een half uur; de rotatie en de
            -- minimumafstand in het where-blok doen het echte werk.
            when is_newyear = 1 and newyear_share > 0 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - newyear_gap_seconds)
            when is_sinterklaas = 1 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - sinterklaas_gap_seconds)
            when is_christmas = 1 then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - tier_cooldown)
            -- Oldies zijn in de avond juist welkom: korte pauze in plaats van de
            -- lange dagpauze uit DagMix.
            when category = 'Oldies' then last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - 86400)
            else last_played is null or last_played < (cast(strftime('%s', 'now') as integer) - tier_cooldown)
        end
),
eligible_pool as (
    select *
    from eligible

    union all

    select
        *,
        rating_weight * play_count_weight * tempo_weight as selection_weight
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
            when 'Hits'        then max(0.0, 1.0 - s.sinterklaas_share - s.christmas_share - s.newyear_share) * 0.060
            when 'Oldies'      then max(0.0, 1.0 - s.sinterklaas_share - s.christmas_share - s.newyear_share) * 0.180
            else                    max(0.0, 1.0 - s.sinterklaas_share - s.christmas_share - s.newyear_share) * 0.760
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
            when e.category = 'Hits'   then 0.060
            when e.category = 'Oldies' then 0.180
            else                            0.760
        end as category_share,
        ct.total_selection_weight,
        -- Zachte rem per groep: het gewicht van een nummer uit een groep die
        -- net al langs kwam gaat omlaag, zonder dat de groep ooit op nul staat.
        -- De ratingverhoudingen binnen de groep blijven ongewijzigd, dus een
        -- recente Nederlandstalige hit komt nog steeds vaker dan een oude.
        e.selection_weight / case
            when e.is_spaans = 1 and e.is_nederlandstalig = 1
                then rgp.spaans_divisor * rgp.nederlandstalig_divisor
            when e.is_spaans = 1 then rgp.spaans_divisor
            when e.is_nederlandstalig = 1 then rgp.nederlandstalig_divisor
            else 1.0
        end as guarded_weight
    from eligible_pool e
    join category_targets ct on ct.category = e.category
    cross join share_context sc
    cross join recent_genre_pressure rgp
),
scored as (
    select
        id,
        primary_artist,
        (
            (((random() & 9223372036854775807) + 1.0) / 9223372036854775808.0)
            / nullif(category_share * guarded_weight / nullif(total_selection_weight, 0), 0)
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
