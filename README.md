# messy-lyrics-embedder

[English](README.md) | [Русский](README.ru.md)

Smart Python CLI & Android app that fetches plain or time-synced (LRC) lyrics from the free [LRCLIB](https://lrclib.net) API and embeds them directly into local **MP3, FLAC, OGG, and M4A** audio files — specifically built to survive **messy, real-world music folders**.

## Android App (APK)

Download the ready-to-install APK for Samsung / Android phones from **[GitHub Releases](https://github.com/Slavanosik/messy-lyrics-embedder/releases/latest)** (`messy-lyrics-embedder-v2.0.0.apk`, Android 8.0+, `arm64-v8a` & `armeabi-v7a`).

- **Quick Single / Multi-Track Mode:** works **without** full storage permission — pick one or more downloaded tracks and embed lyrics in-place.
- **Folder Scan Mode:** scan `/storage/emulated/0/Music` or `/storage/emulated/0/Download` with incremental caching (`lyrics_progress.json`), so after downloading 1 new song, old tracks are skipped in milliseconds.
- **AIMP Karaoke:** enable **Synced LRC timestamps** to embed `[mm:ss.xx]` timestamps straight into `USLT` / `LYRICS`. In AIMP, tap **"Update info from tags"** if a previously played track still shows `(no lyrics)`.
- **Build from source:**
  ```bash
  cd android
  ./gradlew assembleRelease
  ```

## Why another LRCLIB tagger?

Most lyrics taggers assume your music library already has spotless `Artist` / `Title` metadata. Real download folders rarely do. `messy-lyrics-embedder` handles messy libraries cleanly and safely:

- **Cleans dirty filenames & tags automatically:**
  - Website watermarks (`(hitmos.fm)`, `(www.lightaudio.ru)`, `(SkySound.cc)`, `[muzmo.ru]`, etc.) and bitrate tags (`(256 kbps)`).
  - Trailing VK / download numeric IDs (`Artist_-_Track_80612691.mp3`) and duplicate copy suffixes (`(1)`).
  - URL-encoded names (`MGMT%20%e2%80%94%20Little%20Dark%20Age.mp3`).
  - Fancy Unicode math/bold fonts (`𝐓𝐘𝐋𝐄𝐑, 𝐓𝐇𝐄 𝐂𝐑𝐄𝐀𝐓𝐎𝐑 - 𝐍𝐄𝐖 𝐌𝐀𝐆𝐈𝐂 𝐖𝐀𝐍𝐃`).
  - Hyphen-slugged tagless files (`artist-artist-song-name-76.mp3`) with duplicate-prefix deduplication.
  - Swapped `Title - Artist` tags and Cyrillic/Latin transliteration matching.
- **Replaces ad spam in existing lyrics tags:** detects promotional URLs left by download sites inside existing `USLT` tags and overwrites them with real lyrics, while preserving genuine embedded lyrics.
- **Zero-junk protection for instrumentals & SFX:**
  - Skips short sound effects / notifications (`--min-duration`, default `25s`).
  - Skips files explicitly marked `Instrumental` (even underscore-delimited `_Instrumental_` or URL-encoded `%28Instrumental%29`).
  - Respects LRCLIB's `instrumental` flag and checks duration + artist/title similarity before writing anything.
- **Player-friendly tag embedding (including AIMP):**
  - **MP3:** writes `USLT` in **UTF-16** (preserving ID3v2.3 or v2.4 version, album art, and existing tags; falls back to raw `ID3` when MPEG frame sync fails).
  - **FLAC / OGG:** writes UTF-8 Vorbis comment `LYRICS`.
  - **M4A:** writes `©lyr`.
  - **Synced karaoke mode (`--synced`):** embeds `[mm:ss.xx]` LRC timestamps straight into `USLT` / `LYRICS`, which players like **AIMP** (Android & Windows) parse into scrolling karaoke lyrics.
- **Resumable & safe for large libraries:** incremental `--progress-file`, per-file JSON `--report-file`, polite rate limiting, `--dry-run` preview, and `--export-updated` to copy only modified tracks to a separate folder for fast phone transfer.

## Installation

Requires Python 3.9+.

```bash
git clone https://github.com/Slavanosik/messy-lyrics-embedder.git
cd messy-lyrics-embedder
pip install -r requirements.txt
```

Or install as a CLI command:

```bash
pip install .
```

## Usage

### 1. Preview matches without editing files (`--dry-run`)

```bash
python embed_lyrics.py "/path/to/music" --dry-run --limit 20
```

### 2. Embed plain lyrics across a library (with resumable progress & report)

```bash
python embed_lyrics.py "/path/to/music" \
  --recursive \
  --workers 3 \
  --progress-file progress.json \
  --report-file report.json
```

### 3. Embed synced `[mm:ss.xx]` LRC timestamps (karaoke / sing-along)

```bash
python embed_lyrics.py "/path/to/music" --synced
```

### 4. Export only updated files for quick phone sync

```bash
python embed_lyrics.py "/path/to/music" \
  --progress-file progress.json \
  --export-updated "/path/to/updated_tracks"
```

### 5. Custom filename mapping for raw game OST assets (`--custom-map`)

For raw internal filenames without artist/title tags (such as `.ogg` files extracted from games), pass a JSON mapping file (see [`examples/custom_map.example.json`](examples/custom_map.example.json)):

```json
{
  "dontforget.ogg": {
    "artist": "Toby Fox",
    "title": "Don't Forget",
    "synced": true
  }
}
```

```bash
python embed_lyrics.py "/path/to/music" --custom-map examples/custom_map.example.json
```

## CLI Options

| Flag | Default | Description |
| --- | --- | --- |
| `music_dir` | *(required)* | Folder containing audio files |
| `-r`, `--recursive` | `false` | Scan subdirectories recursively |
| `--dry-run` | `false` | Preview matches without writing tags |
| `--synced` | `false` | Prefer synced `[mm:ss.xx]` LRC lyrics when available |
| `--overwrite` | `false` | Overwrite existing valid lyrics (spam/empty tags are always replaced) |
| `--min-duration` | `25.0` | Skip files shorter than `N` seconds |
| `--extensions` | `.mp3 .flac .ogg` | Extensions to process (also supports `.m4a`) |
| `--workers` | `3` | Concurrent worker threads |
| `--rate-limit` | `0.14` | Minimum seconds between LRCLIB requests |
| `--custom-map` | *(none)* | JSON map from raw filenames to artist/title |
| `--progress-file` | *(none)* | Resumable JSON progress cache |
| `--report-file` | *(none)* | Full per-file JSON summary report |
| `--export-updated` | *(none)* | Copy only updated files into a target folder |

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
