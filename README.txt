DagMix v3

IMPORTANT: v2 should be removed before installing this version. v3 fixes the
Custom Skip filename/case issue and substantially simplifies the SQL by building
the genre flags once instead of repeatedly querying genres for every track.

This build also adds a dedicated Sinterklaas schedule:
- Dec 5: 33%
- all other days: 0%

CUSTOM SKIP (uitgeschakeld sinds 22-11-2026)
Custom Skip 3 filtert op het moment dat een nummer start (playlist newsong) en
gooit het nummer uit de wachtrij als een filter matcht. Dat gold ook voor
nummers die je zelf handmatig start: een Kinderliedje of een nummer onder de 2
sterren speelde een paar seconden en werd er daarna uitgegooid.

Daarom staan er sinds 22-11-2026 GEEN filtersets meer in
prefs/CustomSkip3/. De twee oude sets staan veilig in
    prefs/CustomSkip3/uit-20261122-manual/
(met de hand terugzetten = de twee *.cs.xml-bestanden weer een map hoger
zetten en LMS herstarten; de bestandsnaam moet op .cs.xml eindigen, anders
leest de plugin hem alsnog in).

Alle selectieregels zitten nu op twee plekken en geen van beide raakt handmatig
afspelen:
- de playlist-SQL: Live, Karaoke, Kinderliedjes en Kindermuziek vallen altijd
  af, Lounge alleen in SummerMix, minimaal 2 sterren, en de seizoensregels
  (Kerst/Sinterklaas/NewYear)
- `skip_rules` in playlist_engine_config.json: dezelfde genre-uitsluitingen en
  de minimumrating, maar alleen voor wat de engine zelf kiest

Gevolg: de engine zoekt die nummers nog steeds niet zelf uit, maar je kunt ze
wel handmatig starten of in een wachtrij zetten. Ook de DPL-acties in
DagMix.sql (`customskip setfilter dagmix.cs.xml`) blijven staan voor als de
filtersets ooit terugkomen; zonder filtersets doen ze niets.

NA EEN REBOOT (piCorePlayer)
Deze Pi draait alles in RAM; alleen wat in de backup-lijst staat overleeft een
reboot. Twee dingen gingen daar op 4 december 2026 mis:

1. /home/tc/playlist_engine was teruggezet naar de snapshot van 4 oktober
   (oude engine zonder /api/state, oude SQL's, geen sync_ratings.py), omdat er
   sinds die datum geen `pcp bu` meer was gedraaid. Homes flows faalden daardoor
   ("Unknown route: /api/state") en de kerst/hits-regels waren weg.
   => Na ELKE deploy: `pcp bu` (schrijft /mnt/mmcblk0p2/tce/mydata.tgz).
      Controle: `tar tzf /mnt/mmcblk0p2/tce/mydata.tgz | grep playlist_engine`
      en de datum van mydata.tgz.
2. /mnt/music was niet gemount: LMS logde bij elk nummer "File missing" /
   "stream failed to open" en er startte niets. De engine deed het wel, dus
   Homey "werkte" maar er kwam geen muziek.
   Oorzaak: piCorePlayer bewaart het CIFS-wachtwoord URL-escaped
   (NETMOUNTPASS=...%21 in /usr/local/etc/pcp/netmounts.conf) en mount.cifs
   weigert dat met STATUS_LOGON_FAILURE (dmesg: cifs_mount failed -13); bij een
   koude start is de NAS ook niet altijd meteen bereikbaar.
   => `mount_music.sh` (in /home/tc/playlist_engine, bron tools/mount_music.sh)
      leest netmounts.conf via sudo, decodeert het wachtwoord en mount met een
      paar pogingen. bootlocal.sh roept hem aan vóór de watchdog, en de
      watchdog controleert elke ronde (`mount_music.sh --check`) en zet de
      share zo nodig zelf terug. Getest: share losgekoppeld -> binnen één
      ronde weer gemount.

Draait de watchdog na een reboot als root (oude bootlocal), dan kan `tc` hem
niet meer killen en maakt de engine root-bestanden aan. bootlocal start hem
daarom met `su tc -c`. Handmatig herstarten: `sh restart_engine.sh`
(kopie: tools/restart_engine_remote.sh).

LMS PAS STARTEN ALS HET NETWERK KLAAR IS (anders 403 + geen scrobbles)
Op 5/6 december 2026, na een reboot:
- `/settings/...` gaf 403 in de browser (en dus ook geen herstart via de UI),
- de Last.fm-scrobbler logde elke minuut "Couldn't resolve IP address for:
  post.audioscrobbler.com",
- terwijl `nslookup` en `ping` vanaf de shell gewoon werkten.

Oorzaak: LMS bepaalde bij de start zijn eigen IP met een UDP-truc
(Slim::Utils::IPDetect) en gaf na 5 pogingen (60 s uit elkaar) op, en de
DNS-configuratie werd gelezen toen eth0 nog niet klaar was. Daarna blijft:
- `Slim::Utils::Network::serverAddr()` = 127.0.0.1, en omdat `ip_on_different_network()`
dan ALLE LAN-clients als "extern" ziet, geeft LMS 403 op elke instellingenpagina
  (`prefs/server.prefs`: protectSettings: 1).
- De resolver van dat proces werkt niet meer tot een herstart.
Het IP van de Pi klopte wel (192.168.0.54), dus het leek netwerkgerelateerd maar
het zat in de volgorde.

Oplossing: `wait_for_network` in `/opt/bootlocal.sh` (bron tools/bootlocal.sh).
Die wacht (max. 120 s, in stappen van 2 s) tot eth0 een adres heeft, de gateway
bereikbaar is, DNS een naam kan opzoeken én het jaar >= 2024 is, en start dan pas
`pcp_startup.sh` (LMS). Handmatig herstellen zonder reboot:
    sudo /usr/local/etc/init.d/slimserver stop  > /dev/null 2>&1 < /dev/null
    sudo /usr/local/etc/init.d/slimserver start > /dev/null 2>&1 < /dev/null

CHRISTMAS SCHEDULE (local LMS time)
- Dec 5: 0% (Sinterklaas only, never combine the two)
- Dec 1-4: 15%
- Dec 6-8: 20%
- Dec 9-11: 30%
- Dec 12-14: 40%
- Dec 15-20: 50%
- Dec 21-24: 70%
- Dec 25-26: 100%
- Dec 27-Nov 30: 0%

Het aandeel loopt dus in kleinere stappen op (15 -> 20 -> 30 -> 40 -> 50 -> 70
-> 100) in plaats van in grote sprongen. Voor 21 december komt het nooit boven de
50%.
Het is een kans per selectie, geen quotum per uur: op een dag met 20% komt er
gemiddeld ongeveer 1 op de 5inere stappen op (15 -> 20 -> 30 -> 40 -> 50 -> 70
-> 100) in plaats van in grote sprongen. Voor 21 december komt het nooit boven de
50%.
Het is een kans per selectie, geen quotum per uur: op een dag met 20% komt er
gemiddeld ongeveer 1 op de 5 nummers uit de kerstpool.

SINTERKLAAS SCHEDULE (local LMS time)
- Dec 5: 20% in DagMix (07:00-18:00) en 50% in AvondMix (18:00-07:00)
- all other days: 0%

Het aandeel is een kans per selectie, geen quotum per uur. Er zijn maar 19
Sinterklaasnummers en die mogen elkaar normaal pas na 24 uur weer tegenkomen;
op 5 december is die afstand 90 minuten (`sinterklaas_gap_seconds` in de
`settings`-CTE van DagMix.sql en AvondMix.sql), anders waren ze na een paar uur
op en bleef er 's avonds niets over.

On Dec 5 the Sinterklaas tracks are also allowed without a rating, because all
19 of them are unrated and would otherwise never be selected at all.

Let op: dat laatste doet de SQL, maar de engine heeft zijn eigen ratingvloer
(`skip_rules` -> `min_rating_stars` 2,0). Zonder uitzondering gooit de engine de
ongerateerde Sinterklaasnummers daarna alsnog weg (gebeurde op 5 december 2026:
de SQL leverde alle 19 nummers als kandidaat, de engine koos er geen enkele).
Daarom staat in de config:

    "genre_rules": {
      "Sinterklaas": {
        "exempt_from_min_rating": true,
        "exempt_from_tempo_rules": true
      }
    }

- exempt_from_min_rating: laat het genre langs de ratingvloer van de engine
  (2 sterren); zonder dit zijn de 19 onbeoordeelde nummers onzichtbaar.
- exempt_from_tempo_rules: laat het genre ook langs de tempo-regel van de
  engine voor de AvondMix (geen fast/very fast, geen BPM >= 135 zonder
  TEMPO-tag). Dezelfde uitzondering staat in AvondMix.sql zelf bij de twee
tempo-uitsluitingen; zonder die twee bleven er 's avonds maar 9 van de 19
nummers over (de rest heeft bpm 135-158 en geen TEMPO-tag).

De datumgrens blijft in de SQL; de engine laat het genre alleen langs die twee
regels. Gemeten op de live bibliotheek (5 dec 2026, per selectie 8 of 4 nummers):
DagMix 19-22% Sinterklaas, AvondMix 51-53%.
  Nieuwjaarsnummer per uur
- alle andere dagen: 0%
- een nummer dat naast NewYear ook Kerst heeft, volgt gewoon de kerstregels en
  wordt dus nooit tegengehouden; alleen een nummer met ALLEEN NewYear wordt
  buiten 1 januari geweerd
- van de Nieuwjaarsnummers mag er per selectie maar eentje mee: degene die het
  langst geleden speelde. Twee nummers wisselen elkaar zo af in plaats van
  achter elkaar te komen; komt er een nummer bij, dan rolt de rotatie daar
  automatisch in mee
- tussen twee Nieuwjaarsnummers zit altijd minstens een half uur
  (`newyear_gap_seconds`); in de praktijk komt er ongeveer 1 per uur langs
  (gemeten over 24 uur: gemiddeld 61 minuten, altijd afwisselend)
- de engine zet daarnaast hooguit 1 Nieuwjaarsnummer tegelijk in de wachtrij
  (`genre_rules` in playlist_engine_config.json). Zonder die regel speelt een
  genre met twee nummers elk nummer maar één keer per sessie, ook al staat er
  in de SQL een uurlijkse rotatie
- de themaplaylists (Hits, Oldies, 80s...20s, Spaans, Nederlandstalig, Love,
  Party, Kerst, LUCARIX, Summer) weren NewYear-only nummers ook buiten
  1 januari, maar hebben geen eigen Nieuwjaarspool

HITS WINT (sinds 25-11-2026)
Een nummer met het genre Hits speelt altijd mee, ook als het daarnaast een
genre heeft dat normaal geweigerd wordt: Kerst, Sinterklaas, NewYear, Lounge,
Live, Karaoke, Kinderliedjes, Kindermuziek, en in de avond ook Party en Fout.
In elke playlist staat daarom bij elke genre-uitsluiting "or is_hit = 1".

Voorbeeld: het kerstnummer met ook het genre Hits speelt het hele jaar door,
terwijl de andere kerstnummers gewoon tot het kerstseizoen beperkt blijven
(die hebben geen Hits-tag).

Wat NIET verandert:
- de ratingregel (minimaal 2 sterren) blijft gelden, ook voor hits
- de tempo/BPM-regels van DagMix/AvondMix/SummerMix/PartyMix blijven gelden
- het thema van de playlist blijft leidend: een hit uit 2024 komt nog steeds
  niet in 80sMix, een niet-Spaanse hit niet in SpaansMix
- de engine heeft dezelfde regel in `skip_rules` (een hit wordt niet geweigerd
  door exclude_genre)

NORMAL MIX TARGET
- Hits: 35%
- Other: 65%
- Oldies, Party and Fout are no longer explicit target buckets in DagMix

RATING
- < 2 stars: excluded
- unrated: excluded from automatic playback, except Sinterklaas tracks on the
  Sinterklaas day itself (see SINTERKLAAS SCHEDULE)
- 5 stars: weight 8
- 4.5 stars: weight 6
- 4 stars: weight 4
- 3.5 stars: weight 3
- 3 stars: weight 2
- 2.5 stars: weight 1
- 2 stars: weight 0.7

COOLDOWN
- Hits: 5 hours
- Oldies: 14 days
- Fout: 182 days
- Sinterklaas: 24 hours
- Christmas: 24 hours
- Other: 24 hours

The category percentages are target probabilities over time, not exact quotas
in every small DPL batch. Missing/temporarily exhausted categories naturally
allow the remaining categories to fill the batch.

AvondMix now uses the Custom Tag Importer `TEMPO` tag when available:
- excludes `Fast` and `Very Fast`
- strongly prefers `Slow`
- still allows some `Moderate` and `Very Slow`
- falls back gracefully when a track has no imported `TEMPO` value

STANDALONE PLAYLIST ENGINE
For a stable long-term setup with multiple playlists, queue top-up and webhook
control, use the Python engine in this folder:

    python3 playlist_engine.py --config playlist_engine_config.example.json

It keeps the SQL-based selection logic, but replaces the unreliable runtime
parts of DynamicPlaylists4/DynamicMix with a dedicated service that:
- starts a playlist on any LMS player
- keeps adding suitable tracks when the queue runs low
- can keep a managed player session alive through reconnects or an unexpectedly empty queue
- can reopen the current queue item when a managed player stays in play mode but playback time stops advancing
- blijft dezelfde track daarna weer midden in het nummer hangen, dan slaat de engine die track over
  in plaats van nog een power-cycle (een vastloper op één track zit in die track, niet in de receiver)
- kan ook een handmatig gestart liedje redden: blijft een Cast-speler op 0 s hangen, dan power-cyclet de engine de receiver eenmalig (ook zonder engine-sessie)
- does not auto-restart when a user has paused or stopped a player that still has its queue
- exposes a webhook API for Homey or other automation
- keeps skip rules adjustable in JSON instead of hardwiring them into plugins
- supports an explicit playlist catalog so extra SQL playlists can be added cleanly
- can be launched from LMS itself through a thin custom plugin bridge

See also:
    PLAYLIST_ENGINE.md

The preferred stable architecture is now:
- SQL files such as DagMix.sql define the selection logic
- playlist_engine.py owns playback start, queue refill and session state
- Homey calls the HTTP API
- LMS uses the thin bridge in lms_plugin\PlaylistEngineBridge

Quick examples:

    POST /api/start with {"playlist":"DagMix","player_name":"Kantoor"}
    POST /api/start with {"playlist":"DagMix","player_name":"Woonkamer"}
    POST /api/stop with {"player_name":"Kantoor"}

To add another managed playlist later:
- add a new SQL file, for example RustMix.sql
- add it under "playlists" in playlist_engine_config.example.json
- restart the engine
- it will become available to both Homey and the LMS bridge

RATINGS UIT DE BESTANDSTAGS (MusicBee -> LMS)
Nieuwe muziek wordt in MusicBee beoordeeld en die rating staat als POPM-tag in
het mp3-bestand. CustomTagImporter kan die tag naar LMS schrijven, maar versie
1.3.3 doet dat kapot (schrijft "ARRAY(0x...)" als waarde en zet daarna ALLE
ratings op 0). Daarom staat `writeratingstodb` in
prefs/plugin/customtagimporter.prefs op '0' en doet `sync_ratings.py` het werk:

    /home/tc/playlist_engine/sync_ratings.py        (bron: tools/sync_ratings_from_tags.py)

- houdt in `rating_sync.db` bij welke tag-waarde het per nummer laatst zag;
- de TAG is leidend: met `--correct` (wat de watchdog gebruikt) wordt elke
  LMS-rating die afwijkt van de tag meteen rechtgezet, ook als het bestand niet
  is aangeraakt. Zonder die vlag worden alleen nieuwe nummers en gewijzigde
  tags bijgewerkt;
- vult nummers zonder rating en zet nooit iets op 0;
- schrijft via `ratingslight setratingpercentnoclient`, zodat LMS-cache en
  historie (lastRated/prevRating) kloppen;
- dwingt ook de GENRES af: een genre dat niet meer in de TCON-tag staat wordt
  uit LMS verwijderd (LMS zelf laat zo'n oude koppeling staan), en genres die
  daarna nergens meer aan hangen worden opgeruimd. De placeholder
  "Geen genre" blijft staan. Genres toevoegen doet LMS zelf bij de scan.

Conversie (gemeten op deze bibliotheek): de bestanden bevatten zowel de klassieke
WMP-waarden als de waarden die MusicBee zelf voor halve sterren schrijft. Een
lineaire byte/255-formule is dus fout (128 zou dan 2,5 ster worden terwijl
MusicBee 3 ster toont). Daarom een tabel:

    byte  13 -> 0,5 ster       byte 186 -> 3,5 ster
    byte  64 -> 2 ster         byte 196 -> 4 ster
    byte 118 -> 2,5 ster       byte 242 -> 4,5 ster
    byte 128 -> 3 ster         byte 255 -> 5 ster

Tussenliggende bytes worden lineair geinterpoleerd.

LET OP: omdat de tag leidend is, wordt een rating die je in LMS zelf zet (bijv.
via de telefoon) bij de volgende sync weer teruggezet naar de tag. Beoordeel
dus in MusicBee en sla de tags op.

Wanneer draait het: automatisch zodra een bibliotheekscan klaar is (2 minuten
later, zodat LMS zijn nasleep afmaakt), met een dagelijkse run als vangnet. De
watchdog regelt dat; log: `rating_sync.log`.

Let op: een nieuw bestand krijgt pas een rating/genre-controle nadat de
bibliotheekscan het heeft ingelezen (nachtscan 03:00, of handmatig `rescan`);
daarna pakt de sync het op.

Wat hebben we nog van de plugins nodig?
- CustomTagImporter: alleen voor de custom tags (TEMPO/TBPM) die de engine
  gebruikt. `writeratingstodb` moet '0' blijven, anders wist hij ratings.
- RatingsLight: voor de rating-CLI en de dagelijkse back-ups in
  prefs/RatingsLight (die back-ups gebruik je om ratings te herstellen).
- Rescan: de nachtelijke scan.

Herinstallatie van Lyrion (kort):
1. piCorePlayer + LMS, muziekshare op /mnt/music (CIFS), library.db in Cache/.
2. Plugins: CastBridge, PlaylistEngineBridge (lms_plugin/), RatingsLight,
   CustomTagImporter, Rescan. Zet in prefs/plugin/customtagimporter.prefs
   `writeratingstodb: '0'` (enkele quotes!) en doe de castbridge.xml-instellingen
   per device (mp3, sample_rate bij groepen, stop_receiver).
3. Deploy playlist_engine.py + playlist_engine_config.json + watchdog +
   sync_ratings.py in /home/tc/playlist_engine en start de watchdog uit
   /opt/bootlocal.sh.
4. Eenmalig `python3 sync_ratings.py` (ongeveer 10 min: leest alle tags en zet
   de baseline), daarna is elke run enkele seconden.

TIME-ROUTED PLAYLISTS
The engine can also expose one logical playlist that switches source SQL by
local time during queue top-ups. The example config now includes:

- DagAvondMix
    - 07:00-18:00: DagMix
    - 18:00-07:00: AvondMix

Because Kerst and Sinterklaas already live in the SQL, those seasonal changes
still switch automatically at the right date boundaries inside the selected
day or evening profile.

SUMMER MIX (ADDITIONAL PLAYLIST)
SummerMix is an extra playlist next to DagMix, AvondMix and DagAvondMix. The
existing playlists are not changed in any way: SummerMix is only used when
Homey (or the LMS menu) starts it explicitly, for example on a warm day.

Normal days keep using DagAvondMix, so nothing changes there.

What SummerMix does:
- forces roughly 50% of the tracks from the genres Summer and Lounge together
  (Lounge is still a small genre, so it rides along in the same summer block)
- sets Hits to 25% and the remaining Other group to 25%
  (DagMix uses 35% hits and 65% other, so both groups play less often here)
- keeps the rating and playcount weighting of DagMix
- excludes Very Fast at all times, just like DagMix

Note about the Hits percentage: the library currently contains only about 50
tracks tagged with the Hits genre (about 45 eligible after the rating and
cooldown rules). With only one Hits track every 5 hours, the Hits share in
practice tops out around 10%, no matter what target is configured. The 25%
target therefore means "use every Hits track as often as the cooldown allows".
The leftover share flows to Summer/Lounge and Other. As soon as more tracks are
tagged with the Hits genre, SummerMix grows into the 25% on its own.

Evening behaviour (local LMS time 18:00-07:00) is handled inside the SQL:
- no TEMPO Fast or Very Fast tracks anymore
- a mild BPM preference for slower tracks
- Summer and Lounge stay just as important as during the day

Because the day/evening switch is part of SummerMix.sql, this playlist needs
no routing_windows in the config and no extra Python code.

Cooldown:
- Hits: 5 hours
- Summer + Lounge: 12 hours
- Oldies: 14 days
- Fout: 182 days
- Sinterklaas / Christmas / Other: 24 hours

Start SummerMix through the same API:
    POST /api/start with {"playlist":"SummerMix","player_name":"Kantoor"}

PARTY MIX (ADDITIONAL PLAYLIST)
PartyMix is the fifth playlist and, like SummerMix, purely additive: the other
playlists are untouched. It is meant for a party, or as an upbeat background
while working.

What PartyMix does:
- mainly Party tracks (target 80%)
- occasionally a hit (target 20%), but only an energetic one:
  TEMPO Fast or Very Fast, or a BPM of 122 or higher as long as the track is
  not tagged Slow or Very Slow. That BPM rule also applies when a track has no
  TEMPO tag at all.
- rating stays decisive: a higher rating is played clearly more often
- a mild tempo nudge towards fast/very fast, never stronger than a rating step

Always excluded:
- Kerst and Sinterklaas (PartyMix is not seasonal)
- Live, Karaoke, Kinderliedjes and Kindermuziek
- everything below 2 stars

Cooldown:
- Hits: 5 hours
- Party: 24 hours
- Oldies: 14 days
- Fout: 182 days

Note about the hit share: the library has 443 usable Party tracks but only
about 25 hits that are energetic enough. In a normal batch of candidates the
hits land around 15%, and later in a session they taper off simply because
there are no more of them. That matches "now and then a hit".

PartyMix has no day/evening and no seasonal logic: it is always the same
upbeat profile.

Start PartyMix through the same API:
    POST /api/start with {"playlist":"PartyMix","player_name":"Woonkamer"}

EXTRA PLAYLISTS (THEMA-MIXEN)
Naast de dag/avond/seizoen-mixen zijn er twaalf extra playlists die je los kunt
starten wanneer je daar zin in hebt. Ze hebben allemaal dezelfde opzet:

- ze werken volledig op zichzelf: geen dag/avondmodus en geen seizoenslogica,
  dus je kunt ze op elk moment starten
- ze blijven zichzelf verversen (24-uurs cooldown op wat recent speelde)
- Kerst, Sinterklaas, Live, Karaoke, Kinderliedjes en Kindermuziek vallen af.
  Alleen bij KerstMix is Kerst juist de selectie.
- minimaal 2 sterren
- een bewust VLAKKE waarderingscurve: 5* = 2.00, 4.5* = 1.80, 4* = 1.60,
  3.5* = 1.40, 3* = 1.20, 2.5* = 1.00, 2* = 0.80
  Een hoger gewaardeerd nummer wordt dus vaker gekozen, maar niet altijd:
  een 4,5-sterren hit komt echt niet bij elke selectie bovendrijven. Het gaat
  om een gebalanceerde mix, niet om zwart/wit.
- weinig gedraaide nummers krijgen een klein extra duwtje, zodat de playlist
  blijft verversen
- artiesten volgen elkaar niet te snel op: dat regelt de engine met
  artist_repeat_window_tracks (30 nummers), niet de SQL

De twaalf playlists:

    OldiesMix           alle nummers met het genre Oldies
    80sMix              jaartal 1980-1989
    90sMix              jaartal 1990-1999
    00sMix              jaartal 2000-2009
    10sMix              jaartal 2010-2019
    20sMix              jaartal 2020-2029
    SpaansMix           genre Spaans
    NederlandstaligMix  genre Nederlandstalig
    KerstMix            genre Kerst (speelt uitsluitend kerstmuziek)
    LUCARIXMix          alle nummers van LUCARIX
    LoveMix             alle nummers met het genre Love
    HitsMix             de hits van nu (genre Hits)

Wat er in de bibliotheek beschikbaar is (na alle filters):
    OldiesMix 752 | 80sMix 330 | 90sMix 570 | 00sMix 1033 | 10sMix 1184
    20sMix 1120 | SpaansMix 356 | NederlandstaligMix 657 | KerstMix 283
    LUCARIXMix 29 (42 in de kerstperiode) | LoveMix 139 | HitsMix 59

LUCARIXMix is een uitzondering op de andere thema-mixen: de catalogus is klein
(ongeveer 30 nummers buiten de kerstperiode). Daarom gebruikt deze lijst korte
cooldowns (30-120 minuten in plaats van uren tot dagen) en staat de
artiestenblokkade van de engine uit via "artist_repeat_window_tracks": 0 in de
config. Anders zou de engine na het eerste nummer alle andere LUCARIX-tracks
als "dezelfde artiest" wegfilteren. De kerstnummers van LUCARIX doen alleen
mee van 15 november t/m 26 december (plaatselijke tijd).

Starten gaat net als bij de andere playlists:
    POST /api/start with {"playlist":"KerstMix","player_name":"Woonkamer"}
Ze staan ook gewoon in het LMS-menu onder Eigen Playlists.

DIRECT RUNNER ALTERNATIVE
If DynamicPlaylists4 keeps failing even though DagMix.sql returns rows, use the
PowerShell runner in this folder instead:

    .\Invoke-DagMix.ps1

By default it:
- resolves player Kantoor on LMS
- executes the current local DagMix.sql directly against LMS
- attaches persist.db automatically
- replaces the current queue with the first result
- adds the remaining DagMix tracks to the queue
- starts playback directly through LMS

Useful examples:

    .\Invoke-DagMix.ps1 -PlayerName Kantoor
    .\Invoke-DagMix.ps1 -PlayerName Woonkamer -Count 30
    .\Invoke-DagMix.ps1 -PlayerName Kantoor -PreviewOnly

Optional if you still want the DagMix-specific Custom Skip filter before queueing:

    .\Invoke-DagMix.ps1 -PlayerName Kantoor -CustomSkipFilter dagmix.cs.xml

This bypasses DynamicPlaylists4/DynamicMix entirely and is the simplest route
if the SQL itself is correct but the plugin stack remains unreliable.

DON'T STOP THE MUSIC
LMS vult zelf de queue aan als die leegloopt: "Don't Stop The Music" (DSTM). Dat is
handig als iemand losse liedjes, een album of een gewone playlist afspeelt, maar het
zit de engine in de weg zodra een engine-playlist loopt.

De bridge regelt dat nu automatisch:
- zolang de engine een sessie heeft voor die speler houdt DSTM zich stil;
- zodra die sessie weg is (playlist gestopt of de engine is onbereikbaar) doet DSTM
  weer gewoon mee;
- er worden geen voorkeuren van spelers of van jou aangepast.

Techniek: <canConflictWithDSTM> in install.xml plus disableDSTM() in Plugin.pm, de
officiele hook die LMS hiervoor heeft. De bridge haalt elke 20 seconden /api/sessions
op en onthoudt welke spelers de engine beheert. Is de engine langer dan 120 seconden
onbereikbaar, dan valt DSTM weer bij (beter dan stilte).

Uitzetten: zet "suppress_dstm_when_engine_active": false in bridge_config.json en
herstart LMS.

ZIEN WIE DE QUEUE AANPAST (diagnose)
    touch /tmp/playlist_engine_bridge_debug
Daarna schrijft de bridge elk playlist-commando (met parameters, bron en speler) plus
elke DSTM-vraag naar /var/log/slimserver/server.log. Uitzetten:
    rm /tmp/playlist_engine_bridge_debug

WAARDERING = SPEELFREQUENTIE
De rating zegt niet hoe leuk een nummer is, maar hoe vaak het langs mag komen. Alle
playlists werken daarom met pools: 5,0* / 4,5* / 4,0* zijn de hits van nu (samen
meestal zo'n 50 nummers), dan 3,5* (ex-hits), dan de grote 3,0*-basis, dan 2,5*
(oldies/rustig, overdag laag en 's avonds juist vaak) en 2,0* als verrassing.
Binnen de pools geldt een vaste tabel; zie WAARDERING_POOLS.md voor de gewichten,
cooldowns, uitzonderingen (kerst, sinterklaas, fout) en het onderhoud.

Meten wat er echt uit komt:
    python3 tools/rating_mix_report.py --samples 20

GENRE-REM IN DE AVONDMIX
Spaans en Nederlandstalig zijn twee grote groepen met veel oudere klassiekers.
AvondMix (en dus ook DagAvondMix na 18:00) remt die groepen zacht af: hoe meer
nummers er in de laatste 60 minuten uit zo'n groep langskwamen, hoe lager het
gewicht van alle nummers uit die groep. Niets wordt geforceerd en niets wordt
hard uitgesloten: speelde er niets uit de groep, dan is het gewicht normaal en
komt er dus gewoon weer eens een klassieker voorbij. DagMix en de themaplaylists
blijven ongewijzigd. Zie WAARDERING_POOLS.md paragraaf 11.

Bursts droogtesten zonder de Pi (simulatie met de verhoudingen uit de docs):
    python3 tools/sim_mix.py --sql AvondMix.sql --picks 300

LOUNGE ALLEEN IN SUMMERMIX
Het genre Lounge staat in alle mixen uit (DagMix, AvondMix, PartyMix en de
themaplaylists). SummerMix heeft er een eigen categorie van 15%: regelmatig
langskomen, maar nooit overheersend. Omdat het een percentage is en geen vast
aantal nummers, blijft dat ook kloppen als er veel meer lounge-nummers bij komen
(het aandeel blijft 15%, elk nummer wordt zeldzamer).
Handmatig queueen kan gewoon: het is een selectieregel in de SQL, geen filter in
LMS of Custom Skip. Aanpassen: `gf.is_lounge` in de betreffende .sql-bestanden.

CASTBRIDGE: SPELER START NIET / VALT CONTINU WEG (twee bridges)
Symptoom: één speler (bijv. Kantoor) begint steeds geen muziek; de engine logt
om de paar minuten "Playback for <id> never started (queue index .., time
0.00s); power-cycling the Cast receiver" en soms "recovered". In
castbridge.log staan tienduizenden regels per minuut: steeds
"error reading from socket: closed", "slimproto connected" en
"set playername" voor alle spelers.

Oorzaak: er draaien TWEE squeeze2cast-processen met dezelfde castbridge.xml.
Ze melden dezelfde spelers-mac's bij LMS aan; LMS sluit bij elke aanmelding de
verbinding van de andere. De twee bridges gooien elkaar zo in een lus (de
reconnect-storm), en de wachtrij-opdrachten en de audiostream komen bij
verschillende processen terecht -> de Cast-speler start nooit (tijd blijft 0).
Ontstaat als een bridge een LMS-herstart overleeft (ppid 1, wees) en de plugin
daarna een nieuwe bridge start.

Controle:
    ps -o pid,ppid,etime,args | grep "[s]queeze2cast"      (moet 1 regel zijn)
    tail -n 300 /var/log/slimserver/castbridge.log | cut -c1-6 | uniq -c
      (normaal ~250 regels/min; bij een storm >10.000)
    curl -s -d '{"id":1,"method":"slim.request","params":["",["players",0,50]]}' \
        http://127.0.0.1:9000/jsonrpc.js      (geen dubbele namen)

Oplossen (terug naar één bridge, gestart door LMS):
    cp -p /usr/local/slimserver/prefs/castbridge.xml \
          /usr/local/slimserver/prefs/castbridge.xml.bak-$(date +%Y%m%d)
    sudo /usr/local/etc/init.d/slimserver stop > /dev/null 2>&1 < /dev/null
    for p in $(ps -o pid,args | grep "[s]queeze2cast" | awk '{print $1}'); do kill -9 "$p"; done
    sudo /usr/local/etc/init.d/slimserver start > /dev/null 2>&1 < /dev/null
Daarna: precies één bridge met ppid = slimserver.pl en dezelfde
device-instellingen in castbridge.xml (mode mp3, stop_receiver 0, groepen
mp3+96000). Een LMS-herstart zet alle engine-sessies op "suspended"; hervat ze
met POST /api/start (of de Homey-knop).

CASTBRIDGE: WELKE SPELER WELKE MODUS
Deze Pi heeft geen mp3-encoder en geen mp3-decoder: LMS heeft alleen de eigen
binaries sox, flac, faad, mac en wvunpack. De muziekbibliotheek is volledig mp3
(5200+ bestanden), waarvan een groot deel 48 kHz is.

Instellingen in /usr/local/slimserver/prefs/castbridge.xml (bijgewerkt 11-11-2026):

- Beneden, Hele Huis, WoonkamerCombo -> <mode>mp3</mode> + <sample_rate>96000</sample_rate>
  Deze spelers hebben last van de flac-stroom: Kantoor gaf http-fouten en de
  Cast-groepen accepteren geen flac. mp3 wordt 1-op-1 doorgegeven.
  Let op: een nieuwe groep erft de <common>-instellingen (flc/48k) en slaat dan
  het eerste nummer over of stopt na het tweede. Zet hem dan ook op mp3 + 96000.
- WoonkamerCombo heeft daarnaast <send_metadata>1</send_metadata> en
  <send_coverart>1</send_coverart>, zodat de Nest Hub in de groep titel, artiest
  en hoesje toont. Omdat een mp3-stroom geen lengte meedraagt, blijft de
  voortgangsbalk/afstandsbediening daar wel achterwege.
- ALLE speakers hebben sinds 11-11-2026 <stop_receiver>0</stop_receiver> in hun
  device-blok (Kantoor, KantoorSpeaker, Keuken, Woonkamer, Slaapkamer, Beneden,
  Hele Huis, WoonkamerCombo). Alleen de TV's houden de <common>-waarde (1).
  Zonder dat stopt de bridge bij elke sprong in een nummer de Cast-receiver en
  start hem daarna opnieuw; het apparaat laat dan zijn "verbonden"-geluidje
  horen en een seek duurt ~6 s. Met 0 blijft de sessie leven: een seek hervat in
  ~1,5-3 s en zonder geluidje. Aanleiding: een seek naar het eind van een nummer
  bleef op Kantoor 45 s op dezelfde tijd staan (de engine zette de speler
  daarna uit); met 0 loopt de tijd door en gaat het nummer gewoon over in de
  volgende.
  Let op: dit is geen instelling die de plugin-UI kent, dus na het opslaan van
  de CastBridge-instellingen in LMS kan hij verdwijnen - controleer dan
  castbridge.xml.

  Bewerken (de bridge herschrijft het bestand bij elke netwerkscan, dus NOOIT
  met een draaiende bridge):
    1. sudo /usr/local/etc/init.d/slimserver stop     (bridge-proces moet weg zijn)
    2. line-based editen, daarna valideren:
       python3.11 -c "import xml.etree.ElementTree as ET; ET.parse('<pad>/castbridge.xml')"
    3. sudo /usr/local/etc/init.d/slimserver start > /dev/null 2>&1 < /dev/null
       (ALLE fds redirecten: start je LMS vanuit een SSH-sessie zonder
       redirectie, dan hangt de daemon aan je pty en sterft hij zodra de
       sessie sluit)
    4. controleer dat de macs gelijk zijn gebleven en dat de sleutel er na een
       minuut nog staat (autosave):
       grep -c "<stop_receiver>0</stop_receiver>" castbridge.xml
- KantoorSpeaker (JBL) -> <mode>mp3</mode>, zonder <sample_rate> (erft 48000), plus
  <send_metadata>0</send_metadata> en <send_coverart>0</send_coverart>.
  De JBL heeft geen scherm; metadata en hoesjes kosten hem bij elke trackwissel
  extra werk. Sinds die twee uit staan zijn de lange stiltes bij een wissel
  (14-15 s) niet meer gezien; gemeten wissels: 1,5-5 s.
  Nadeel: een mp3-stroom heeft geen lengte, dus op een Nest Hub met scherm tonen
  deze spelers geen voortgangsbalk en geen afstandsbediening.
  Let op: een nieuw toegevoegde speaker erft de <common>-instellingen (flc/48k).
  Stopt een nieuw apparaat na een paar seconden? Zet hem dan ook op mp3 + 96000.
  OPSTARTGELUIDJE (de "pling"): de JBL laat dat horen als de Cast-receiver
  gelanceerd wordt. De bridge heeft daar geen instelling voor (alleen mode,
  sample_rate, send_metadata, send_coverart, stop_receiver, media_volume,
  auto_play, binding). Wat wél helpt: de receiver niet opnieuw laten starten.
  Daarom staat KantoorSpeaker in de config onder "keep_powered_on": de engine
  doet bij een stop nog steeds stoppen + wachtrij legen, maar geen `power 0`.
  De Cast-sessie blijft dan in leven en bij de volgende start is er geen LAUNCH
  (en dus geen pling). Zet daar alleen spelers zonder scherm in.
- METADATA PER APPARAAT (sinds 6 december 2026): alle apparaten behalve de JBL
  hebben nu expliciet <send_metadata>1</send_metadata> en
  <send_coverart>1</send_coverart> in hun eigen <device>-blok. In de <common>
  stonden die al op 1, maar de ervaring op 6 december was dat Nest Hubs met een
  scherm alleen nog "Streaming from LMS" toonden (dat is de titel die de bridge
  gebruikt als er geen metadata meegaat). Expliciet per apparaat maakt dat
  onafhankelijk van de overerving; een apparaat toevoegen dat wél metadata moet
  tonen: zet de twee regels in het blok (of laat ze weg en test of de hub de
  titel toont).

- Kantoor -> sinds 11-11-2026 <mode>mp3</mode> (zelfde profiel als de JBL, geen
  <sample_rate>). Daarvoor erfde hij flc uit <common>: de bridge converteerde
  dan elke mp3 naar flac en serveerde die als
  http://192.168.0.54:<poort>/bridge-N.flac aan de speaker. Met mp3 geeft de
  bridge het bestand 1-op-1 door (bridge-N.mp3) en zakt het CPU-gebruik van de
  bridge van ~6% naar ~1%. Let op: die conversie zit IN de bridge, er draait
  geen flac/sox-proces van LMS - "geen transcoder in ps" betekent dus niet dat
  er niets omgerekend wordt. Controleer met:
    grep -a "bridge-[0-9]*\.[a-z0-9]*" /var/log/slimserver/castbridge.log

- Woonkamer, Slaapkamer, Keuken, TV, TV Slaapkamer -> <mode>flc</mode> +
  <sample_rate>48000</sample_rate> (als default in het <common>-blok).
  Flac draagt wel een lengte mee, dus het scherm toont de voortgangsbalk, de
  eindtijd en de vorige/volgende-knoppen. 48000 in plaats van de oude 96000
  halveert het verkeer.

- Bridge-log aanzetten (handig bij "speler stopt zonder opdracht"):
    prefs/plugin/castbridge.prefs -> logging: 1
    castbridge.xml -> <cast_log>debug</cast_log> (en eventueel slimproto_log)
  De bridge start dan met -f /var/log/slimserver/castbridge.log (~2 MB per uur
  op tmpfs). Daarin staan de CASTV2-berichten: MEDIA_STATUS IDLE/PAUSED van het
  apparaat zelf, en http-fouten op de LMS-stroom. Daarna weer logging: 0 en de
  logniveaus op info zetten (vereist een LMS-herstart).

Regel: zet nooit een <sample_rate> die LAGER is dan de bron. Bij 44,1 kHz- en
48 kHz-bestanden met een lagere doelwaarde moet LMS omrekenen, en dat kan zonder
mp3-encoder niet:

    Error: Couldn't create command line for mp3 playback for [file:///...]

Gevolg: het afspelen stopt na een of twee nummers. 48000 of hoger is veilig;
voor de mp3-spelers is 96000 de bewezen waarde.

Controle:
    grep -c "Couldn't create command line" /var/log/slimserver/server.log
    # moet 0 blijven

Bij twijfel de config terugzetten kan met:
    /usr/local/slimserver/prefs/castbridge.xml.bak-20261011-rate     (voor de mp3/flac-keuzes)
    /usr/local/slimserver/prefs/castbridge.xml.bak-20261111-seekfix  (voor stop_receiver)


STOPPEN NA HET HUIDIGE NUMMER (via de API / Homey)
    POST http://192.168.0.54:8787/api/stop
    Header: X-API-Key: <token>
    Body: {"player_name":"Slaapkamer","when":"track"}

De engine knipt de wachtrij meteen terug tot het nummer dat nu speelt - dat is
in LMS direct zichtbaar (je ziet dat hij gaat stoppen) en het volgende nummer
kan daardoor niet meer beginnen. Het lopende nummer speelt gewoon door.

Daarna zet de engine de speler uit op het moment dat dit nummer klaar is:
stoppen, wachtrij leeg, `power 0`, sessie opgeruimd. Daardoor laat de bridge het
Cast-apparaat meteen los en keert het scherm direct terug naar zijn eigen
weergave (zonder de 30 s durende "receiver"-melding).

Wanneer rondt hij af? Drie gevallen, alle drie zonder gokken:
- de waker ziet dat het nummer op zijn einde staat (`time` >= `duration` - 0,4 s);
- LMS is doorgeschoven naar de volgende queue-index;
- de speler staat stil of gepauzeerd.

Die waker is een klein achtergrondproces dat tijdens een wachtende stop elke
0,4 s de lichte status ophaalt. Een gewone timer op "duratie + 1 s" bleek te grof:
LMS schuift namelijk meteen door en de CastBridge start het volgende nummer soms
binnen een seconde, waardoor je dat nummer heel even hoorde voordat de stop
ingreep (6 december 2026, Kantoor). Nu wordt er gestopt op het moment dat het
nummer klaar is, dus je hoort geen volgend nummer. Daarna wordt de wachtrij
leeggemaakt en de speler uitgezet - zoals altijd.

De wachtrij werd op 6 december even niet meer afgeknipt, omdat `playlist delete`
een enkele keer LMS het huidige nummer opnieuw liet openen (zelfde liedje nog een
keer). Bij hertest bleek dat niet reproduceerbaar: 1 tot 6 deletes achter elkaar
lieten het nummer gewoon doorspelen (tijd liep door, geen nieuwe `newsong`).
Daarom knippen we weer gewoon, in één keer bij de druk op de knop. Mocht een
speler zich ooit toch verslikken, dan rondt de waker alsnog af aan het einde van
het nummer.
Let op: een CastBridge-speler die zijn wachtrij heeft leeggespeeld blijft soms op
`pause` staan in plaats van op `stop`. Beide tellen als "klaar": de engine zet de
speler uit en ruimt de sessie op. Zonder dat bleef de sessie met de vlag hangen en
deed de volgende druk op de knop een harde stop (wachtrij leeg, niets gestart)
in plaats van opnieuw te beginnen.
Zonder "when" (of met "when":"now") stopt alleen het beheer van de engine, zoals
voorheen. In Homey: een HTTP-request-kaartje met bovenstaande body.

DONT STOP THE MUSIC (DSTM) MAG NIET BIJSPRINGEN
LMS heeft de plugin "Don't Stop The Music" (onderdeel van LastMix) die de wachtrij
vult zodra hij bijna leeg is. Die vecht met "stoppen na dit nummer": de engine
knipte de wachtrij af tot het huidige nummer, DSTM vulde hem binnen enkele
seconden weer aan, de engine knipte opnieuw, enz. (Sinds 6 december 2026 knipt de
engine niet meer, maar het onderdrukken van DSTM blijft nodig: anders blijft de
speler doorgaan.) In het LMS-log zie je dan afwisselend playlist delete (engine)
en playlist addtracks (DSTM). Soms speelde daardoor zelfs hetzelfde nummer nog
een keer.

Oplossing: de plugin PlaylistEngineBridge (install.xml + Plugin.pm) meldt via
<canConflictWithDSTM>1</canConflictWithDSTM> en disableDSTM() dat DSTM moet
wijken zolang de engine een sessie voor die speler heeft. De plugin haalt elke
20 s /api/sessions op in een hulpproces en zet de spelerslijst in
/tmp/playlist_engine_bridge_sessions.json (max. 120 s oud; ouder = engine
onbereikbaar en DSTM mag weer bijspringen).

Controle:
    ls -la /tmp/playlist_engine_bridge_sessions.json     # moet bestaan en recent zijn
    grep -i "Engine-sessies\|sessielijst" /var/log/slimserver/server.log
    touch /tmp/playlist_engine_bridge_debug              # logt elke DSTM-vraag
    grep "DSTM-vraag" /var/log/slimserver/server.log | tail
    # -> "engine actief = ja, DSTM blijft eraf" tijdens een sessie
    rm /tmp/playlist_engine_bridge_debug                 # daarna weer uit

Let op: na de reboot van 4 december kwam hier de oude pluginversie 0.1.0 terug
(zonder DSTM-onderdrukking) omdat /home/tc/lms_plugin uit de backup-snapshot kwam.
Zonder die onderdrukking werkt "stoppen na dit nummer" niet meer. Controleer na
elke reboot:
    grep -c canConflictWithDSTM /usr/local/slimserver/Plugins/PlaylistEngineBridge/install.xml
    grep -c disableDSTM /usr/local/slimserver/Plugins/PlaylistEngineBridge/Plugin.pm
Beide moeten 1 zijn; anders de repo-versie uploaden naar /home/tc/lms_plugin EN
/usr/local/slimserver/Plugins en LMS herstarten.

DIRECT STOPPEN (hard)
    POST http://192.168.0.54:8787/api/stop
    Header: X-API-Key: <token>
    Body: {"player_name":"Slaapkamer","when":"hard"}

Dit stopt de weergave meteen: stop, wachtrij leeg, speler uit en de engine-sessie
opgeruimd. Daarna kan niets de stream nog hervatten. "now" laat alleen het beheer
los; "hard" (ook "hard-stop", "immediate", "force" of "stop") stopt echt.

ÉÉN KNOP, DRIE STANDEN (aanbevolen voor Homey)
    POST http://192.168.0.54:8787/api/toggle
    Header: X-API-Key: <token>
    Body: {"player_name":"Slaapkamer","playlist":"DagAvondMix"}

De engine kent de stand en beslist, dus Homey hoeft geen toestand bij te houden:

- geen sessie            -> playlist starten            (state: playing)
- sessie, geen vlag      -> stoppen na dit nummer        (state: stopping_after_track)
- sessie met die vlag    -> direct alles stoppen         (state: stopped)

De knop kijkt alleen naar de vlag in de sessie - geen metingen aan `mode` of aan
de speeltijd. Dat is bewust: een versie die dat wel deed startte op 6 december
2026 een nieuwe lijst terwijl er nog gespeeld werd, en was daardoor
onvoorspelbaar. Zodra het laatste nummer klaar is, ruimt de engine de sessie zelf
op (timer + onderhoudslus), dus de volgende druk start gewoon weer.
Staat de speler stil of gepauzeerd terwijl de sessie nog bestaat (bijv. omdat je
in de LMS-app zelf stopte), dan rondt de eerste druk het beheer af (speler uit,
sessie weg) en start de tweede druk de playlist.
Let op: zit er in een kamer meer dan ��n speler, gebruik dan `"room":"Kantoor"`
in plaats van `player_name`; de engine kiest dan de speler die daadwerkelijk
uitlegt. Met een vaste `player_name` bedien je precies die ene speler - ook als
de muziek in die kamer op een andere speler loopt.

Elke druk op de fysieke knop stuurt dus dezelfde POST, ongeacht de stand van de
virtuele schakelaar. De response bevat "state" en "stop_pending" als je de
schakelaar wilt bijwerken; de knopflow hoeft er niets mee te doen.

MUZIEK HERVATTEN NA EEN ONDERBREKING VAN BUITENAF (deurbel/live-feed)
    POST http://192.168.0.54:8787/api/resume
    Header: X-API-Key: <token>
    Body: {"player_name":"Slaapkamer"}          (of {"room":"Slaapkamer"})

Als een Cast-speler bezet wordt door iets anders (deurbel-feed, live view), stopt
onze muziek en blijft de wachtrij staan. De engine hervat dat automatisch: na
`engine.auto_resume_after_suspend_seconds` (nu **25 s**) gaat hij verder op
dezelfde plek - hetzelfde nummer, dezelfde positie, dus niet het lied opnieuw.
De positie wordt onthouden op het moment dat de sessie stil kwam te staan.

Waarom 25 s: de deurbel-feed duurt ongeveer 20 s; hervatten tijdens de feed zou
ertegen vechten. Is de speler na die tijd alweer zelf aan het spelen, dan doet de
engine niets.

De engine controleert daarna of het ook écht begint: hij kijkt een paar seconden
of de speeltijd vooruitloopt en stuurt de startopdracht zo nodig opnieuw (max. 3
keer). Vlak na een overname is de bridge soms nog bezig de receiver op te starten
en dan verdwijnt de eerste `play` in het niets - dat gebeurde op 11 december om
15:05 (speler kwam terug op de oude positie maar liep niet). In het log staat dan
`Hervat ... (gestart=True)`.

Handmatig kan ook (bijv. direct na een korte onderbreking):

    POST http://192.168.0.54:8787/api/resume
    Header: X-API-Key: <token>
    Body: {"player_name":"Slaapkamer"}          (of {"room":"Slaapkamer"})

Antwoord: `{"ok":true,"resumed":true,"index":0,"position":22.3}` of
`{"ok":true,"resumed":false,"reason":"playing"}` als er al weer muziek liep.
Zonder sessie: 404 (`er valt niets te hervatten`).

Let op: LMS meldt een onderbreking van buitenaf als `mode=stop` met de wachtrij
intact - precies hetzelfde als wanneer iemand zelf op de Chromecast op stop
drukt. Automatisch hervatten betekent dus ook dat zo'n handmatige stop na 25 s
terugkomt. Daarom: stop de muziek via Homey (de knop), dan ruimt de engine de
sessie op en wordt er niets hervat. Wil je het toch uit hebben, zet de waarde op
0.

AANKONDIGING OP ALLE SPELENDE SPELERS

AANKONDIGING OP ALLE SPELENDE SPELERS
    POST http://192.168.0.54:8787/api/announce
    Header: X-API-Key: <token>
    Body: {"track_id": 5263}

Eén verzoek voor alle spelers tegelijk: de engine zet dat nummer als VOLGENDE in
de wachtrij van elke speler die nu echt afspeelt (mode=play). Spelers die uit
staan, gepauzeerd zijn of niet verbonden zijn worden overgeslagen - die gaan dus
niet aan van een aankondiging.

Met "immediate": true wordt het nummer wél meteen gedraaid: het wordt als
volgende in de wachtrij gezet en het nummer dat nu speelt wordt overgeslagen.
Handig voor een alarm of de deurbel.
    Body: {"track_id": 5263, "immediate": true}
(ook goed: "immediate": 1 | "true" | "yes"; de query-vorm mag ook:
 /api/announce?track_id=5263&immediate=true)

De engine springt niet blind "één verder": invoegen en doorschuiven zijn twee
losse LMS-verzoeken en die kunnen elkaar net kruisen (de insert is dan nog niet
verwerkt en de speler schiet voorbij de aankondiging). Daarom zoekt hij de
aankondiging op in de wachtrij, springt naar die index en controleert daarna of
hij ook echt speelt - met een paar pogingen. Lukt dat niet, dan staat de speler
met een fout in "failed" en blijft het nummer gewoon in de wachtrij staan.
Let op: staat er een "stop na dit nummer" open op die speler, dan knipt de engine
de wachtrij weer af en hoor je de aankondiging niet; zonder immediate blijft die
stop gewoon gelden.

Response:
    {"ok":true,"track_id":5263,"title":"Omroepbericht",
     "inserted":[{"player_name":"Kantoor","player_id":"..."}],
     "skipped":[{"player_name":"Laptop","player_id":"...","reason":"offline"}],
     "failed":[]}

Redenen in "skipped": offline, mode=stop, mode=pause. Een onbekend track_id geeft
HTTP 404 met de melding dat het nummer niet in de LMS-bibliotheek staat.
Beperken tot één speler of kamer kan ook:
    {"track_id":5263,"player_name":"Kantoor"}
    {"track_id":5263,"room":"Slaapkamer"}

In Homey dus één HTTP-request-kaartje voor de hele aankondiging in plaats van per
speler een eigen kaartje. Het track_id vind je in LMS bij de nummergegevens.
Let op: staan spelers in LMS gesynchroniseerd, dan kan de groep de wachtrij alsnog
op elkaar afstemmen; de engine zet het nummer per speler in de wachtrij.

SNELHEID VAN EEN START
De engine logt per start één regel met de opbouw:
    Start DagMix on cc:cc:...: select 1.97s, receiver 0.01s, queue 0.26s, total 2.24s
- select   : playlist-SQL en trackkeuze (dit is normaal het grootste deel)
- receiver : power-on of, alleen als de receiver aan stond maar lang niets deed,
             een power-cycle; staat de speler al uit, dan kost dit vrijwel niets
- queue    : eerste track starten en de rest in één verzoek toevoegen
Zo zie je meteen waar tijd verloren gaat als een start weer langzaam voelt.

SPEELT ER IETS? (voor notificaties en andere flows)
    GET http://192.168.0.54:8787/api/state?player_name=KantoorSpeaker&token=<token>
    -> {"player_id":"...","player_name":"KantoorSpeaker","playing":true,
        "session":true,"stop_pending":false,"state":"playing",
        "playlist":"DagAvondMix","mode":"play","power":1}

Voor de simpelste vergelijking in een Advanced Flow is er ook platte tekst:
    GET http://192.168.0.54:8787/api/playing?player_name=KantoorSpeaker&token=<token>
    -> true
    -> false

Betekenis van de velden:
- online       : de speler is nu met LMS verbonden (bij een laptop die uit staat
                 dus false; het is dan geen fout)
- session      : de engine beheert een playlist op deze speler (dit is precies
                 wat de oude virtuele schakelaar "aan" betekende)
- playing      : LMS speelt nu daadwerkelijk af (ook als dat buiten de engine om gaat)
- paused       : de speler staat gepauzeerd
- stop_pending : er loopt een "stop na dit nummer"
- state        : idle | external | playing | suspended | stopping_after_track | offline

IS DE SPELER ONLINE? (voor flows die op een specifieke speler mikken)
    GET http://192.168.0.54:8787/api/online?player_name=Laptop&token=<token>
    -> true
    -> false

Een laptop met squeezelite verdwijnt uit LMS zodra hij uit gaat. Dat is een
normale stand, geen fout: /api/online zegt dan false en /api/state geeft
    {"player_name":"Laptop","online":false,"state":"offline","playing":false,
     "session":false,"volume":null,"muted":null}
Zodra de speler weer verbonden is, staat online op true en werken /api/playing,
/api/control en de rest gewoon. /api/playing geeft voor een onbekende of offline
speler nu "false" in plaats van een fout, zodat een Flow geen mislukte kaart
krijgt. /api/players heeft naast connected ook een veld online.

Advies voor Homey: laat een Flow eerst /api/online checken en stuur pas daarna een
/api/control- of /api/start-opdracht. Zo'n Flow kun je periodiek laten lopen
(bijv. elke minuut met een timer-kaart) om te merken dat de laptop weer aan staat.

Advies voor notificaties:
- wil je "playlist actief" aanhouden zoals vroeger -> gebruik session
- wil je "er is nu geluid" -> gebruik playing

Voorbeeld in Homey (Advanced Flow): HTTP GET met "JSON" aan, daarna een
logica-kaart op de tag playing of session. Of gebruik /api/playing en vergelijk
de tekst met true.

VOLUME, PAUZE EN SKIPPEN (STREAM DECK / HOMEY)
    POST http://192.168.0.54:8787/api/control
    Header: X-API-Key: <token>
    Body: {"room":"Kantoor","action":"volume_up"}

Een kamer met twee spelers (Kantoor = Cast, Laptop = squeezelite): de engine
kiest zelf welke speler de knop krijgt.

1. de speler die nu speelt;
2. anders de speler die gepauzeerd staat;
3. anders de speler die het laatst speelde (blijft bewaard in de state-db);
4. anders de speler die aan staat;
5. anders de standaardspeler van de kamer.

Op `power` alleen is niet te vertrouwen: squeezelite meldt altijd "aan" zolang
de laptop aan staat, terwijl een Cast-speler tussen twee sessies uit staat.

Acties (action):
    volume_up / volume_down      stap uit de config (standaard 5)
    volume + "delta": 10         eigen stap (wordt afgekapt op 0..100)
    volume + "value": 35         absolute waarde
    mute                         aan/uit wisselen (ook: mute_on / mute_off)
    play_pause                   pauzeren of hervatten
    next / previous              volgende of vorige in de wachtrij

Response:
    {"ok":true,"action":"volume_up","room":"Kantoor","player_name":"Laptop",
     "resolved_by":"playing","mode":"play","playing":true,"paused":false,
     "volume":47,"muted":false,"changed":{"volume_from":42,"volume_to":47}}

`resolved_by` zegt waarom die speler gekozen is: playing, paused, last_active,
powered_on, default, first_member, explicit of only_playing.

Een vaste speler forceren: {"room":"Kantoor","player_name":"Laptop","action":"next"}
(of "player_id"). Zonder "room" en zonder speler pakt de engine de enige speler
die nu speelt.

Kamer instellen in playlist_engine_config.json (daarna de engine herstarten):
    "rooms": {
      "Kantoor": {"players": ["Kantoor", "Laptop"], "default": "Kantoor", "volume_step": 5}
    }
Korter mag ook: "rooms": {"Kantoor": ["Kantoor", "Laptop"]}

Wie is nu de actieve speler in een kamer?
    GET http://192.168.0.54:8787/api/zone?room=Kantoor&token=<token>
    -> {"room":"Kantoor","player_name":"Laptop","resolved_by":"playing",
        "mode":"play","playing":true,"volume":47,"muted":false,"members":[...]}

/api/state, /api/playing en /api/toggle accepteren nu ook ?room=Kantoor.

STREAM DECK VIA HOMEY (per toets één Flow)
1. Stream Deck: zet de Homey-plugin op een toets en kies "Start Flow".
2. Homey: maak een Flow met de actie Logic -> "Make a web request":
     Method : POST
     URL    : http://192.168.0.54:8787/api/control
     Header : Content-Type: application/json
              X-API-Key: <token>
     Body   : {"room":"Kantoor","action":"volume_up"}
3. Herhaal dat voor volume_down, play_pause, next, previous en mute.

Let op:
- next/previous via de API tellen niet als skip-storm; de engine slaat de
  power-cycle dus over en twee keer snel drukken is veilig.
- next/previous werken alleen als de speler speelt of gepauzeerd staat. Op een
  stilstaande speler antwoordt de engine met 409: LMS zou bij `playlist index +1`
  de weergave starten, en dat hoort een transportknop niet te doen.
- Pauzeren laat de sessie intact: na play gaat het bijvullen gewoon verder.
- previous werkt alleen binnen wat nog in de wachtrij staat.
- Mute op de Cast-speler gaat via de bridge naar het Cast-volume; geeft de
  bridge dat niet door, gebruik dan volume (of zet hem op 0 en terug).
- mute is een echte toggle, dus ook een tweede druk vlak erna wisselt goed. Geeft
  het apparaat de stand nog niet terug, dan staat "mute_confirmed": false in de
  response; de opdracht is dan wel verstuurd.
- resolved_by is de snelste manier om te zien of de keuze klopt als een toets
  eens de verkeerde speler lijkt te pakken.
