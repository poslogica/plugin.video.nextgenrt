# HANDOFF — plugin.video.nextgenrt

## Objective
Improve the NextGen RT Kodi addons. Clone of `poslogica/plugin.video.nextgenrt`,
working on branch **`improve_rt`** (tracks `origin/feat/improve_rt`).
Scope requested by the user: **all addons in the repo**, with TV Series suspected broken.

## Status
✅ **Audit complete, fixed, and fully verified — including playback — against live upstreams.**
Version bumped 1.0.65 → **1.0.66**; `addons.xml` + `.md5` regenerated.
ℹ️ rtdoc.tv was returning HTTP 500 on every content page during the audit and **recovered
mid-session (~19:22 NZDT)**. All playback paths were then verified end to end.

## What changed
- **v1.0.67 — artwork.** Every listing row now carries a thumbnail.
  - `plugin.video.nextgenrttvseries` — series posters (18/18) and episode stills (10/10)
    from the cards' `<img data-src="https://cdn.arteldoc.com/...">`.
  - `plugin.video.nextgenpresstv` — `//cdn.presstv.co.uk/Photo/...` card images; the
    card `alt` text is now the title (much better than the URL slug, e.g.
    "Ajax Operation: The 1953 coup in Iran" instead of "Ajax Operation 1953").
  - `plugin.video.nextgenrt` — 7 generated 640x360 channel tiles in
    `resources/media/`, produced by `.devtools/make_channel_tiles.py`. RT exposes no
    usable per-channel 16:9 art (only the English `live-en.jpeg` exists; every other
    `live-<lang>.jpeg` 404s, and the `og:image` logos range from 150x150 to 1920x1080).
  - `plugin.video.nextgenrtfilms` — real stills, but RT only server-renders ~37 film
    cards and its "load more" pager is AJAX (`/listing/<id>/page_full_pagination.html`
    returns one fixed card whatever `page`/`limit` is sent). So the addon now **opens on
    "latest" films** (37/37 with stills) with an **"All Films (A-Z)"** entry for the full
    377-film catalogue, which falls back to the addon fanart for older entries.
- `plugin.video.nextgenrt/resources/lib/main.py` — RT News channels.
- `plugin.video.nextgenrtfilms/resources/lib/main.py` — film catalogue.
- `plugin.video.nextgenrttvseries/resources/lib/main.py` — series/episodes.
- `plugin.video.nextgenpresstv/resources/lib/main.py` — PressTV.
- `plugin.video.nextgenrt/resources/language/en-US/strings.po` — dropped `#32011` (RT America).
- `plugin.video.nextgenpresstv/resources/language/en-US/strings.po` — added `#32018`.
- All four `addon.xml` — version, changelog, websites; **fixed malformed XML** in
  `plugin.video.nextgenrt/addon.xml` (leading newline before the declaration).
- `README.md` — 7 channels not 8, addon table, troubleshooting, dev/testing section.
- `addons.xml` + `addons.xml.md5` — regenerated (md5 `5f795fb0e06b873e74ba13057a8dcca7`).
- `.devtools/` — new Kodi API stub + smoke test (never shipped in the zips).

## Root causes found (evidence)

1. **TV Series was broken by wrong assumptions, not just an outage.** The old
   `_extract_episodes_list()` assumed the series page listed *every* season
   inline and **divided the episode count evenly across the detected season
   count**. In reality each season lives in its own `div.seasons__slider`.
   It also raised `ZeroDivisionError` when episodes < seasons, and
   `seasons[season_idx // episodes_per_season]` could IndexError. The `/serials`
   index regexes matched **0** links on today's page (now a JS SPA shell).
   → Rewritten to parse each slider and read the season number from the
   slider's own `aria-label`; `sitemap.xml` fallback for the series list.
   Verified against archived pages: 1-season (10 eps), 2-season (20/100), 3-season (11/8/20).

2. **RT Films had no complete catalogue source.** The original JSON endpoint
   (`rtd.rt.com/films/?json=true…`) no longer returns JSON — it now serves the
   rt.doc SPA as `text/html`, so `json.loads()` threw and the folder came up
   empty. Worse, neither remaining source is complete:
   `sitemap.xml` lists ~340 films but is **stale** (highest film id ~735 while
   the site publishes ~3395), and the `/films` listing server-renders only the
   newest ~37 — its pager is AJAX, so `?page=N` returns byte-identical markup.
   A pure-sitemap or pure-listing scrape therefore hides films either way.
   → Response is validated before parsing, and the catalogue is a **union by
   slug** (377 films, 7 pages) with the listing's real programme titles layered
   on top.

3. **PressTV moved to `presstv.co.uk` — and only `www.` works.** The origin
   `193.32.220.195` serves a *different* certificate per vhost, and two of them
   serve the **expired** `CN=presstv.co.uk` (notAfter 2026-11-22):

   | vhost | cert served | result |
   |---|---|---|
   | `www.presstv.co.uk` | `*.presstv.co.uk`, valid to **2027-05-24** (CDN `sm.mncdn.com`) | ✅ works |
   | `presstv.co.uk` (bare) | `presstv.co.uk` — **expired** | ✗ TLS fails |
   | `www.presstv.ir` | `presstv.co.uk` — **expired** again | ✗ TLS fails |
   | `presstv.ir` (apex) | `*.presstv.ir`, valid to 2027-04-09 | ✅ TLS ok, 302 → `www.presstv.co.uk` |

   The old addon called `www.presstv.ir`, i.e. the specific vhost with the wrong
   expired cert — that is why it died outright. `BASE_URL` must stay
   `https://www.presstv.co.uk` (the `www` is load-bearing; dropping it points at
   the expired-cert origin). All extracted links are rebuilt against `BASE_URL`,
   so they inherit the good host. VOD moved to `video.presstv.co.uk`, live to
   `live.presstv.co.uk` (both valid `*.presstv.co.uk`); the old
   `preview.presstv.ir` MP4 host is gone.

4. **RT News: dead channel + dead page.** `rtd.rt.com/on-air/` now redirects to
   the rtdoc.tv homepage (no stream) and the code special-cased that host to one
   extractor with no fallback. RT America is defunct (`rtamerica.rttv.com` → 404,
   `/on-air/rt-america-air` just redirects to `/on-air/`). → switched to
   `en.rtdoc.tv/live`, dropped US, canonical domains, playlist fallback.

5. **Kodi 19 would crash on every listing.** `addon.xml` declares
   `xbmc.python 3.0.1` (Kodi 19) but the code called
   `list_item.getVideoInfoTag()`, which only exists from Kodi 20.
   → `apply_info()` shim: `getVideoInfoTag()` when present, `setInfo()` otherwise.
   Tested both paths.

6. **Transport hygiene.** No URL-encoding of `?url=` params (series/film URLs
   contain `/` and `:`), and gzip was only handled in two of four addons.
   → `urlencode()` everywhere + gzip-aware `_decode_body()` in all four.

7. **Silent failures.** All addons called `endOfDirectory()` on an empty list, so
   a down site looked like an empty folder. → notifications + `succeeded=False`.

## Verified

- RT News: all **7** channels resolve a live `#EXTM3U` playlist (scraped, not just the fallback).
- PressTV: root menu 9 items; section 601 → 9 docs; `/doc` → 30 docs; live and VOD
  resolve; VOD master has 4 variants and a `media_*.ts` segment returns 200 (MPEG-TS).
- RT Films: **377 films over 7 pages** (sitemap ∪ listing, 0 duplicates), real titles applied.
- Playback matrix, all `ok=True`: PressTV VOD + live, RT News Global + Documentaries,
  RT Films, TV Series episode.
- TV Series: 12 series from sitemap (site index is empty); season parsing validated
  on 5 archived pages.
- All four: `py_compile` clean, run clean under both the Kodi 20 and Kodi 19 stub paths.
- All `addon.xml` and `addons.xml` are well-formed; `addons.xml.md5` matches.

## Next steps
1. ✅ **rtdoc.tv recovered** and every playback path is verified: RT Films and TV
   Series episodes resolve to `cdn.arteldoc.com/m3u8/…` playlists that return real
   `media_*.ts` segments (~105 KB each). If the 500s come back (Go panic on a nil
   `*elastic.Client`), the addons report it instead of showing an empty folder.
   Re-check any time with `.devtools/smoke_test.py`.
2. ✅ Pushed — `improve_rt` is at `7307368` on `origin/feat/improve_rt`.
   To release: merge into `main`. The `auto-release` workflow only runs on `main`;
   it bumps the patch again, builds the four zips, publishes a GitHub release and
   uploads to archive.org.
3. Consider whether `inputstream.adaptive` should stay a hard `<requires>` for
   RT Films / TV Series — with `application/vnd.apple.mpegurl` set, plain ffmpeg
   can play HLS too.

## Gotchas & commands

```bash
export SSL_CERT_FILE="$(python3 -c 'import certifi;print(certifi.where())')"   # local-only quirk
python3 .devtools/smoke_test.py all
for a in plugin.video.*/; do python3 -m py_compile "$a/resources/lib/main.py"; done
```

- **Local TLS quirk:** this Mac's Python.org `cert.pem` is stale and lacks the
  **Actalis TLS Server RSA Root CA 2025** root that `*.presstv.co.uk` chains to,
  so `urlopen` fails with *"self-signed certificate in certificate chain"* while
  `curl` (system keychain) succeeds. This is **not** an addon bug — do not disable
  verification in the addons. Kodi ships its own CA bundle. Set `SSL_CERT_FILE` as
  above for local testing.
- rtdoc.tv serves gzip to anything that asks. `curl` needs `--compressed`, and
  `urlopen` must not be handed raw bytes.
- `addons.xml` is generated by CI by `sed`-extracting `<addon>…</addon>` from each
  addon dir, in the order rt, tvseries, presstv, rtf ilms; `.md5` is the hash of
  the file with no filename appended.
- `repository.nextgenrt` is deliberately **not** listed inside `addons.xml`.
- `repository.nextgenrt/addon.xml` points at
  `archive.org/download/nextgenrtkodirepository/` — verified 200 for both
  `addons.xml` and `addons.xml.md5`.
- Pushing to `improve_rt` does **not** cut a release; only `main` triggers
  `.github/workflows/auto-release.yml`.
