"""Smart CLI tool for fetching and embedding lyrics from LRCLIB into messy local music libraries.

Handles dirty filenames (website watermarks, VK numeric IDs, URL-encoding, fancy Unicode fonts,
hyphen slugs, swapped artist/title, Cyrillic/Latin transliteration), cleans ad spam from existing
USLT tags, guards against false matches on instrumentals/SFX, and writes player-friendly tags
(UTF-16 USLT for MP3, LYRICS for FLAC/OGG, ©lyr for M4A) including synced LRC timestamps.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import urllib.parse
from typing import Any, Dict, List, Optional, Sequence, Tuple

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import Encoding, ID3, USLT
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from mutagen.oggvorbis import OggVorbis
import requests

SUPPORTED_EXTENSIONS = (".mp3", ".ogg", ".flac", ".m4a")

# Explicit markers that the audio file itself is an instrumental / karaoke / SFX track
INSTRUMENTAL_FILE_RE = re.compile(
    r"(?:\b(?:instrumental|инструментал|минусовка|минус|sound\s*effect|sfx|white\s*noise|ringtone|рингтон)\b"
    r"|guit_only|guitar_only|no_?guit(?:ar)?)",
    re.IGNORECASE,
)

# Markers that explain why track duration may legitimately differ from the studio version
MODIFIED_TEMPO_OR_EDIT_RE = re.compile(
    r"\b(?:sped\s*up|speed\s*up|slowed|reverb|nightcore|daycore|extended|remix|mix|edit|"
    r"acoustic|cover|live|version|flip|mashup|bass\s*boost(?:ed)?)\b",
    re.IGNORECASE,
)

# Website watermarks inside parentheses/brackets
SITE_WATERMARK_RE = re.compile(
    r"[\(\[][^)\]]*\b(?:hitmos\.fm|lightaudio\.ru|mp3\.mn|zvyki\.com|audio-vk\d*\.ru|"
    r"online-audio-converter\.com|zaycev\.net|muzofond|sefon|drivemusic|musmore|mp3party|"
    r"kissvk|vk\.com|muzmo\.ru|skysound\.cc|hotplayer\.ru|ipleer\.com|rilds\.com|"
    r"www\.[a-z0-9.-]+\.[a-z]{2,6}|[a-z0-9-]+\.(?:fm|ru|com|net|org|mn|me|su|cc|pm|info))\b[^)\]]*[\)\]]",
    re.IGNORECASE,
)

BITRATE_RE = re.compile(r"[\(\[]\s*\d{2,4}\s*kbps\s*[\)\]]", re.IGNORECASE)
COPY_SUFFIX_RE = re.compile(r"\s*\(\d+\)\s*$")
VK_ID_SUFFIX_RE = re.compile(r"[_-]\d{6,10}$")
SLUG_NUM_SUFFIX_RE = re.compile(r"-\d{1,4}$")
HEX_HASH_RE = re.compile(r"^[0-9a-f]{32}\b", re.IGNORECASE)

LEADING_TRACK_NUM_RE = re.compile(r"^(?:\d{1,2}\s*[-.]\s*\d{1,3}\.?|\d{1,3}\s*[-.])\s+")

FEAT_SPLIT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with|x|&)\s+", re.IGNORECASE)
PAREN_EXTRA_RE = re.compile(
    r"[\(\[][^)\]]*(?:feat\.?|ft\.?|prod\.?|из фильма|ost|soundtrack|official|video|audio|"
    r"lyrics?|remaster(?:ed)?|album\s*edit|radio\s*edit|extended|sped\s*up|speed\s*up|"
    r"slowed|reverb|cover|version|bonus\s*track)[^)\]]*[\)\]]",
    re.IGNORECASE,
)

SPAM_LYRICS_RE = re.compile(
    r"(?:https?://|www\.|muzmo\.|zaycev\.|hitmos\.|lightaudio\.|бесплатная\s+музыка|скачать\s+mp3)",
    re.IGNORECASE,
)

RU_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit_ru(text: str) -> str:
    return "".join(RU_TO_LAT.get(ch, ch) for ch in text.lower())


def clean_basic(text: str) -> str:
    if not text:
        return ""
    if "%" in text:
        try:
            text = urllib.parse.unquote(text)
        except Exception:
            pass
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2014", " - ").replace("\u2013", " - ").replace("\u2212", "-")
    text = SITE_WATERMARK_RE.sub(" ", text)
    text = BITRATE_RE.sub(" ", text)
    text = COPY_SUFFIX_RE.sub("", text)
    text = VK_ID_SUFFIX_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip(" _-")


def strip_title_extras(title: str) -> str:
    cleaned = PAREN_EXTRA_RE.sub(" ", title)
    cleaned = re.sub(r"\s+-\s*(?:feat\.?|ft\.?|prod\.?)\b.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:feat\.?|ft\.?|prod\.?)\b.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^\d{1,3}\.?\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -_")


def strip_all_parens(text: str) -> str:
    cleaned = re.sub(r"[\(\[][^)\]]*[\)\]]", " ", text)
    cleaned = re.sub(r"^\d{1,3}\.?\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -_")


def strip_artist_extras(artist: str) -> str:
    # Strip parenthetical translations like "Katy Perry (Кэти Перри)" while keeping "Tyler, The Creator"
    cleaned = re.sub(r"\s*[\(\[][^)\]]+[\)\]]", "", artist)
    cleaned = FEAT_SPLIT_RE.split(cleaned)[0]
    cleaned = re.split(r",(?!\s+the\b)\s*", cleaned, flags=re.IGNORECASE)[0]
    return re.sub(r"\s+", " ", cleaned).strip(" -_")


def is_valid_existing_lyrics(text: str) -> bool:
    stripped = text.strip()
    if not stripped or len(stripped) < 60:
        return False
    if SPAM_LYRICS_RE.search(stripped):
        return False
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    return len(lines) >= 4


def norm_compare(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    text = text.replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def tokens_of(text: str) -> List[str]:
    return [tok for tok in norm_compare(text).split() if tok]


def similarity(a: str, b: str) -> float:
    na, nb = norm_compare(a), norm_compare(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) >= 3 and len(nb) >= 3 and (na in nb or nb in na):
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        st, lt = set(shorter.split()), set(longer.split())
        if st and st.issubset(lt):
            return max(0.88, len(shorter) / len(longer))
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    tratio = difflib.SequenceMatcher(None, translit_ru(na), translit_ru(nb)).ratio()
    return max(ratio, tratio)


def dedup_repeated_phrase(words: List[str]) -> List[str]:
    for k in (3, 2, 1):
        if len(words) >= 2 * k and words[:k] == words[k : 2 * k]:
            if len(words) > 2 * k:
                return words[k:]
    return words


def parse_filename(stem: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Parse a filename stem into (artist, title, slug_query)."""
    raw = stem
    if "%" in raw:
        try:
            raw = urllib.parse.unquote(raw)
        except Exception:
            pass
    raw = unicodedata.normalize("NFKC", raw)
    raw = COPY_SUFFIX_RE.sub("", raw)
    raw = SITE_WATERMARK_RE.sub(" ", raw)
    raw = BITRATE_RE.sub(" ", raw)
    raw = VK_ID_SUFFIX_RE.sub("", raw)

    if "_-_" in raw and " - " not in raw:
        raw = raw.replace("_-_", " - ").replace("_", " ")
    elif "_" in raw and " " not in raw:
        raw = raw.replace("_", " ")

    raw = raw.replace("\u2014", " - ").replace("\u2013", " - ")
    raw = re.sub(r"\s+", " ", raw).strip()

    parts_dash = [p.strip() for p in raw.split(" - ") if p.strip()]
    if len(parts_dash) >= 3 and re.fullmatch(r"\d{1,3}", parts_dash[0]):
        parts_dash = parts_dash[1:]

    if len(parts_dash) >= 2:
        artist = clean_basic(parts_dash[0])
        title = clean_basic(" - ".join(parts_dash[1:]))
        if artist and title and not re.fullmatch(r"\d{1,3}", artist):
            return artist, title, None

    # Hyphen-slugged filename like "artist-artist-track-name-76"
    if " " not in raw and raw.count("-") >= 2:
        slug = SLUG_NUM_SUFFIX_RE.sub("", raw)
        words = dedup_repeated_phrase([w for w in slug.split("-") if w])
        if len(words) >= 2:
            return None, None, " ".join(words)

    cleaned_single = clean_basic(LEADING_TRACK_NUM_RE.sub("", raw))
    return None, cleaned_single or None, None


def inspect_audio(filepath: str, allowed_exts: Sequence[str] = SUPPORTED_EXTENSIONS) -> Dict[str, Any]:
    fn = os.path.basename(filepath)
    ext = os.path.splitext(fn)[1].lower()
    info: Dict[str, Any] = {
        "filename": fn,
        "ext": ext,
        "valid": False,
        "duration": None,
        "has_lyrics": False,
        "tag_artist": None,
        "tag_title": None,
        "tag_album": None,
        "error": None,
    }
    if ext not in allowed_exts:
        info["error"] = f"skipped_extension:{ext}"
        return info

    f = None
    try:
        f = mutagen.File(filepath, easy=False)
        if f is None and ext == ".mp3":
            f = MP3(filepath)
    except Exception as exc:
        if ext == ".mp3":
            try:
                id3_only = ID3(filepath)
                info["valid"] = True
                info["duration"] = None
                for k in id3_only.keys():
                    if "USLT" in k.upper() or "SYLT" in k.upper():
                        if is_valid_existing_lyrics(str(id3_only[k])):
                            info["has_lyrics"] = True
                            break
                if "TPE1" in id3_only and str(id3_only["TPE1"]).strip():
                    info["tag_artist"] = str(id3_only["TPE1"]).strip()
                if "TIT2" in id3_only and str(id3_only["TIT2"]).strip():
                    info["tag_title"] = str(id3_only["TIT2"]).strip()
                if "TALB" in id3_only and str(id3_only["TALB"]).strip():
                    info["tag_album"] = str(id3_only["TALB"]).strip()
                return info
            except Exception:
                pass
        info["error"] = f"unreadable:{exc}"
        return info

    if f is None or not getattr(f, "info", None):
        info["error"] = "unrecognized_format"
        return info

    info["valid"] = True
    info["duration"] = float(f.info.length)

    if f.tags:
        for k in f.tags.keys():
            ku = k.upper()
            if "USLT" in ku or "SYLT" in ku or ku in ("LYRICS", "UNSYNCEDLYRICS") or k == "\xa9lyr":
                val = f.tags[k]
                if hasattr(val, "text"):
                    t = val.text
                    txt = "\n".join(t) if isinstance(t, list) else str(t)
                elif isinstance(val, list):
                    txt = "\n".join(str(x) for x in val)
                else:
                    txt = str(val)
                if is_valid_existing_lyrics(txt):
                    info["has_lyrics"] = True
                    break

    try:
        easy = mutagen.File(filepath, easy=True)
        if easy and easy.tags:
            a = easy.tags.get("artist", [None])[0]
            t = easy.tags.get("title", [None])[0]
            alb = easy.tags.get("album", [None])[0]
            info["tag_artist"] = a.strip() if a and a.strip() else None
            info["tag_title"] = t.strip() if t and t.strip() else None
            info["tag_album"] = alb.strip() if alb and alb.strip() else None
    except Exception:
        pass

    return info


class RateLimitedLRCLib:
    """Thread-safe, cached, rate-limited client for the public LRCLIB API."""

    def __init__(self, min_interval: float = 0.14, user_agent: str = "messy-lyrics-embedder/1.0"):
        self.min_interval = min_interval
        self.user_agent = user_agent
        self._lock = threading.Lock()
        self._last_req = 0.0
        self._cache: Dict[str, List[Dict[str, Any]]] = {}
        self._cache_lock = threading.Lock()
        self._local = threading.local()

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            session = requests.Session()
            session.headers.update({"User-Agent": self.user_agent})
            self._local.session = session
        return self._local.session

    def search(self, params: Dict[str, str]) -> List[Dict[str, Any]]:
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        with self._cache_lock:
            if key in self._cache:
                return self._cache[key]

        for attempt in range(3):
            with self._lock:
                now = time.monotonic()
                wait = self.min_interval - (now - self._last_req)
                if wait > 0:
                    time.sleep(wait)
                self._last_req = time.monotonic()

            try:
                resp = self._session().get(
                    "https://lrclib.net/api/search", params=params, timeout=12
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        with self._cache_lock:
                            self._cache[key] = data
                        return data
                    return []
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                else:
                    return []
            except Exception:
                time.sleep(1.0 * (attempt + 1))
        return []


def is_junk_lyrics(text: str) -> bool:
    if not text:
        return True
    stripped = text.strip()
    if len(stripped) < 25:
        return True
    return stripped.lower() in ("[instrumental]", "(instrumental)", "instrumental", "инструментал")


def extract_candidate_text(cand: Dict[str, Any], prefer_synced: bool) -> Tuple[str, bool]:
    synced = (cand.get("syncedLyrics") or "").strip()
    plain = (cand.get("plainLyrics") or "").strip()
    if prefer_synced and synced and not is_junk_lyrics(synced):
        return synced, True
    if plain and not is_junk_lyrics(plain):
        return plain, False
    if synced and not is_junk_lyrics(synced):
        return synced, True
    return "", False


def score_candidate(
    cand: Dict[str, Any],
    artist_variants: List[str],
    title_variants: List[str],
    slug_tokens: Optional[List[str]],
    file_dur: Optional[float],
    allow_tempo_diff: bool,
    prefer_synced: bool = False,
) -> Tuple[float, str]:
    c_artist = cand.get("artistName") or ""
    c_title = cand.get("trackName") or ""
    c_dur = cand.get("duration")
    c_instr = bool(cand.get("instrumental"))
    c_text, is_synced = extract_candidate_text(cand, prefer_synced)

    c_artist_base = strip_artist_extras(clean_basic(c_artist))
    c_title_base = strip_title_extras(clean_basic(c_title))

    dur_diff = (
        abs(file_dur - float(c_dur))
        if (file_dur is not None and c_dur is not None)
        else 0.0
    )

    if not artist_variants and slug_tokens:
        ct_a = tokens_of(c_artist_base)
        ct_t = tokens_of(c_title_base)
        slug_set = set(slug_tokens)
        slug_trans = set(translit_ru(" ".join(slug_tokens)).split())
        ca_trans = set(translit_ru(" ".join(ct_a)).split())
        ct_trans = set(translit_ru(" ".join(ct_t)).split())

        a_ok = bool(ct_a) and (set(ct_a).issubset(slug_set) or ca_trans.issubset(slug_trans))
        t_ok = bool(ct_t) and (set(ct_t).issubset(slug_set) or ct_trans.issubset(slug_trans))
        if not (a_ok and t_ok):
            return -1.0, "slug_mismatch"
        if file_dur is not None and c_dur is not None and dur_diff > (35.0 if allow_tempo_diff else 10.0):
            return -1.0, "slug_dur_mismatch"
        if c_instr:
            return -2.0, "explicit_instrumental"
        if not c_text:
            return -1.0, "empty_lyrics"
        sync_bonus = 0.03 if (prefer_synced and is_synced) else 0.0
        return 0.92 - min(dur_diff, 30.0) * 0.003 + sync_bonus, "slug_verified"

    if not artist_variants or not title_variants:
        return -1.0, "missing_artist_or_title"

    best_a = max(
        max(similarity(av, c_artist), similarity(av, c_artist_base))
        for av in artist_variants
        if av
    )
    best_t = max(
        max(similarity(tv, c_title), similarity(tv, c_title_base))
        for tv in title_variants
        if tv
    )

    swap_a = max(
        max(similarity(tv, c_artist), similarity(tv, c_artist_base))
        for tv in title_variants
        if tv
    )
    swap_t = max(
        max(similarity(av, c_title), similarity(av, c_title_base))
        for av in artist_variants
        if av
    )

    if (swap_a + swap_t) > (best_a + best_t) and swap_a >= 0.80 and swap_t >= 0.80:
        a_sim, t_sim = swap_a, swap_t
    else:
        a_sim, t_sim = best_a, best_t

    min_req = 0.90 if file_dur is None else 0.72
    if a_sim < min_req or t_sim < min_req:
        return -1.0, f"low_sim(a={a_sim:.2f},t={t_sim:.2f})"

    max_dur_diff = 12.0
    if allow_tempo_diff:
        max_dur_diff = 90.0 if (a_sim >= 0.86 and t_sim >= 0.86) else 20.0
    elif a_sim >= 0.90 and t_sim >= 0.90:
        max_dur_diff = 35.0

    if file_dur is not None and c_dur is not None and dur_diff > max_dur_diff:
        return -1.0, f"dur_diff({dur_diff:.1f}s>{max_dur_diff}s)"

    if c_instr and a_sim >= 0.88 and t_sim >= 0.88 and dur_diff <= 8.0:
        return -2.0, "explicit_instrumental"

    if c_instr or not c_text:
        return -1.0, "empty_or_instr"

    dur_bonus = max(0.0, 1.0 - min(dur_diff, 40.0) / 40.0) * 0.15
    sync_bonus = 0.04 if (prefer_synced and is_synced) else 0.0
    score = (a_sim * 0.425) + (t_sim * 0.425) + dur_bonus + sync_bonus
    return score, f"ok(a={a_sim:.2f},t={t_sim:.2f},dt={dur_diff:.1f}s)"


def load_custom_map(path: Optional[str]) -> Dict[str, Dict[str, Any]]:
    if not path:
        return {}
    with open(path, "r", encoding="utf-8") as fp:
        raw = json.load(fp)
    result: Dict[str, Dict[str, Any]] = {}
    for k, v in raw.items():
        kl = k.lower()
        if isinstance(v, list) and len(v) >= 2:
            result[kl] = {"artist": str(v[0]), "title": str(v[1]), "synced": False}
        elif isinstance(v, dict) and v.get("artist") and v.get("title"):
            result[kl] = {
                "artist": str(v["artist"]),
                "title": str(v["title"]),
                "synced": bool(v.get("synced", False)),
            }
    return result


def find_lyrics_for_track(
    meta: Dict[str, Any],
    client: RateLimitedLRCLib,
    *,
    min_duration: float = 25.0,
    overwrite: bool = False,
    prefer_synced: bool = False,
    custom_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    fn = meta["filename"]
    ext = meta["ext"]
    stem = os.path.splitext(fn)[0]

    if not meta["valid"]:
        return {"status": "skipped", "reason": meta["error"]}
    if meta["has_lyrics"] and not overwrite:
        return {"status": "skipped", "reason": "already_has_lyrics"}

    dur = meta["duration"]
    fn_low = fn.lower()
    custom_entry = (custom_map or {}).get(fn_low)

    if custom_entry:
        artist_variants = [custom_entry["artist"]]
        title_variants = [custom_entry["title"]]
        slug_tokens = None
        allow_tempo = True
        want_synced = prefer_synced or bool(custom_entry.get("synced"))
    else:
        if dur is not None and dur < min_duration:
            return {"status": "skipped", "reason": f"too_short({dur:.1f}s)"}

        decoded_stem = urllib.parse.unquote(stem) if "%" in stem else stem
        decoded_stem = unicodedata.normalize("NFKC", decoded_stem)
        combined_text = re.sub(r"[_]+", " ", f"{decoded_stem} {meta['tag_title'] or ''}")
        if INSTRUMENTAL_FILE_RE.search(combined_text):
            return {"status": "skipped", "reason": "explicit_instrumental_name"}

        if HEX_HASH_RE.match(stem) and not (meta["tag_artist"] and meta["tag_title"]):
            return {"status": "skipped", "reason": "hash_filename_no_tags"}

        fn_artist, fn_title, slug_query = parse_filename(stem)

        tag_artist = clean_basic(meta["tag_artist"] or "")
        tag_title = clean_basic(meta["tag_title"] or "")
        if tag_artist.lower() in ("unknown", "unknown artist", "неизвестный исполнитель"):
            tag_artist = ""
        if re.fullmatch(r"track\s*\d+", tag_title, flags=re.IGNORECASE):
            tag_title = ""

        if ext == ".ogg" and not tag_artist and not fn_artist:
            return {"status": "skipped", "reason": "raw_ogg_no_artist"}

        artist_variants = []
        for a in (
            tag_artist,
            strip_artist_extras(tag_artist),
            fn_artist,
            strip_artist_extras(fn_artist or ""),
        ):
            if a and a not in artist_variants:
                artist_variants.append(a)

        title_variants = []
        for t in (
            tag_title,
            strip_title_extras(tag_title),
            strip_all_parens(tag_title),
            fn_title,
            strip_title_extras(fn_title or ""),
            strip_all_parens(fn_title or ""),
        ):
            if t and t not in title_variants:
                title_variants.append(t)

        slug_tokens = tokens_of(slug_query) if slug_query else None

        if not artist_variants and not slug_tokens:
            return {"status": "skipped", "reason": "no_artist_info"}

        allow_tempo = bool(
            MODIFIED_TEMPO_OR_EDIT_RE.search(
                f"{decoded_stem} {meta['tag_title'] or ''} {meta['tag_artist'] or ''}"
            )
        )
        want_synced = prefer_synced

    queries: List[Dict[str, str]] = []
    if artist_variants and title_variants:
        queries.append({"artist_name": artist_variants[0], "track_name": title_variants[0]})
        for av in artist_variants[:2]:
            for tv in title_variants[:3]:
                q_cand = {"q": f"{av} {tv}"}
                if q_cand not in queries:
                    queries.append(q_cand)
        q_last = {"q": f"{artist_variants[-1]} {title_variants[-1]}"}
        if q_last not in queries:
            queries.append(q_last)
        queries = queries[:5]
    elif slug_tokens:
        queries.append({"q": " ".join(slug_tokens)})

    best_cand = None
    best_score = -1.0
    best_note = "no_results"

    for q in queries:
        results = client.search(q)
        saw_explicit_instr = False
        for cand in results:
            sc, note = score_candidate(
                cand,
                artist_variants,
                title_variants,
                slug_tokens,
                dur,
                allow_tempo,
                prefer_synced=want_synced,
            )
            if sc == -2.0:
                saw_explicit_instr = True
            elif sc > best_score:
                best_score = sc
                best_cand = cand
                best_note = note

        if best_score >= (0.92 if want_synced else 0.88):
            break
        if saw_explicit_instr and best_score < 0:
            return {"status": "not_found", "reason": "confirmed_instrumental_in_db"}

    if best_cand and best_score >= 0.78:
        lyrics_raw, is_synced = extract_candidate_text(best_cand, want_synced)
        lyrics = lyrics_raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        return {
            "status": "found",
            "synced": is_synced,
            "score": round(min(best_score, 1.0), 3),
            "note": best_note,
            "matched_artist": best_cand.get("artistName"),
            "matched_title": best_cand.get("trackName"),
            "matched_duration": best_cand.get("duration"),
            "lyrics": lyrics,
        }

    return {"status": "not_found", "reason": best_note}


def write_lyrics_tag(filepath: str, ext: str, lyrics: str) -> None:
    if ext == ".mp3":
        try:
            audio = MP3(filepath)
            if audio.tags is None:
                audio.add_tags()
                v2_ver = 3
            else:
                v2_ver = 3 if audio.tags.version[:2] == (2, 3) else 4
                audio.tags.delall("USLT")
            audio.tags.add(USLT(encoding=Encoding.UTF16, lang="eng", desc="", text=lyrics))
            audio.save(v2_version=v2_ver)
        except Exception:
            try:
                tags = ID3(filepath)
                v2_ver = 3 if tags.version[:2] == (2, 3) else 4
                tags.delall("USLT")
            except Exception:
                tags = ID3()
                v2_ver = 3
            tags.add(USLT(encoding=Encoding.UTF16, lang="eng", desc="", text=lyrics))
            tags.save(filepath, v2_version=v2_ver)
    elif ext == ".ogg":
        audio = OggVorbis(filepath)
        audio["LYRICS"] = [lyrics]
        audio.save()
    elif ext == ".flac":
        audio = FLAC(filepath)
        audio["LYRICS"] = [lyrics]
        audio.save()
    elif ext == ".m4a":
        audio = MP4(filepath)
        audio["\xa9lyr"] = [lyrics]
        audio.save()
    else:
        raise ValueError(f"Unsupported extension for writing: {ext}")


def discover_files(music_dir: str, recursive: bool, specific_files: Optional[List[str]]) -> List[str]:
    if specific_files:
        return [
            f for f in specific_files if os.path.isfile(os.path.join(music_dir, f))
        ]
    found: List[str] = []
    if recursive:
        for root, _, filenames in os.walk(music_dir):
            for fn in filenames:
                rel = os.path.relpath(os.path.join(root, fn), music_dir)
                found.append(rel)
    else:
        for fn in os.listdir(music_dir):
            if os.path.isfile(os.path.join(music_dir, fn)):
                found.append(fn)
    return sorted(found)


def export_updated_files(music_dir: str, export_dir: str, progress: Dict[str, Any]) -> int:
    os.makedirs(export_dir, exist_ok=True)
    copied = 0
    for rel_path, item in sorted(progress.items()):
        if item.get("status") not in ("embedded", "embedded_synced"):
            continue
        src = os.path.join(music_dir, rel_path)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(export_dir, rel_path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    return copied


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="messy-lyrics-embedder",
        description="Fetch and embed lyrics from LRCLIB into messy local MP3/FLAC/OGG/M4A libraries.",
    )
    parser.add_argument("music_dir", help="Path to the folder containing your audio files.")
    parser.add_argument("-r", "--recursive", action="store_true", help="Scan subdirectories recursively.")
    parser.add_argument("--dry-run", action="store_true", help="Search and score matches without modifying files.")
    parser.add_argument(
        "--synced",
        action="store_true",
        help="Prefer synced LRC timestamps [mm:ss.xx] (embedded directly into USLT/LYRICS for AIMP & compatible players).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing valid lyrics tags (spam/empty tags are always replaced).",
    )
    parser.add_argument(
        "--min-duration",
        type=float,
        default=25.0,
        help="Skip audio shorter than N seconds (default: 25.0).",
    )
    parser.add_argument(
        "--extensions",
        nargs="+",
        default=[".mp3", ".flac", ".ogg"],
        help="Audio extensions to process (default: .mp3 .flac .ogg; also supports .m4a).",
    )
    parser.add_argument("--limit", type=int, default=0, help="Process at most N files.")
    parser.add_argument("--files", nargs="*", help="Specific relative filenames inside music_dir to process.")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent worker threads (default: 3).")
    parser.add_argument("--rate-limit", type=float, default=0.14, help="Min seconds between LRCLIB requests (default: 0.14).")
    parser.add_argument("--custom-map", default="", help="Optional JSON file mapping raw filenames to Artist/Title.")
    parser.add_argument("--progress-file", default="", help="Path to JSON file for resumable progress.")
    parser.add_argument("--report-file", default="", help="Path to JSON file for detailed final report.")
    parser.add_argument(
        "--export-updated",
        default="",
        help="Optional directory to copy only files updated with lyrics (useful for USB phone sync).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    music_dir = os.path.abspath(args.music_dir)
    if not os.path.isdir(music_dir):
        print(f"Error: directory not found: {music_dir}")
        return 1

    allowed_exts = tuple(e.lower() if e.startswith(".") else f".{e.lower()}" for e in args.extensions)
    custom_map = load_custom_map(args.custom_map) if args.custom_map else {}

    all_files = discover_files(music_dir, args.recursive, args.files)
    if args.limit > 0:
        all_files = all_files[: args.limit]

    progress: Dict[str, Any] = {}
    if args.progress_file and os.path.exists(args.progress_file) and not args.dry_run:
        try:
            with open(args.progress_file, "r", encoding="utf-8") as fp:
                progress = json.load(fp)
        except Exception:
            progress = {}

    to_process = [f for f in all_files if f not in progress]
    print(
        f"Total files: {len(all_files)} | Cached in progress: {len(all_files) - len(to_process)} | Remaining: {len(to_process)}",
        flush=True,
    )

    client = RateLimitedLRCLib(min_interval=args.rate_limit)

    def handle_one(rel_path: str) -> Tuple[str, Dict[str, Any]]:
        fp = os.path.join(music_dir, rel_path)
        meta = inspect_audio(fp, allowed_exts=allowed_exts)
        res = find_lyrics_for_track(
            meta,
            client,
            min_duration=args.min_duration,
            overwrite=args.overwrite,
            prefer_synced=args.synced,
            custom_map=custom_map,
        )
        res["ext"] = meta["ext"]
        res["duration"] = meta["duration"]
        if res["status"] == "found" and not args.dry_run:
            try:
                write_lyrics_tag(fp, meta["ext"], res["lyrics"])
                res["status"] = "embedded_synced" if res.get("synced") else "embedded"
            except Exception as exc:
                res["status"] = "write_error"
                res["error"] = str(exc)
        if "lyrics" in res:
            lyr = res.pop("lyrics")
            res["lyrics_chars"] = len(lyr)
            res["lyrics_preview"] = lyr[:140].replace("\n", " / ")
        return rel_path, res

    done_count = 0
    counts: Dict[str, int] = {}
    t0 = time.time()

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futures = {ex.submit(handle_one, rel): rel for rel in to_process}
        for fut in concurrent.futures.as_completed(futures):
            rel, res = fut.result()
            reason_str = str(res.get("reason") or res.get("error") or "")
            is_drive_disconnect = (
                "No such file or directory" in reason_str
                or "[Errno 22]" in reason_str
                or not os.path.isdir(music_dir)
            )
            if not is_drive_disconnect:
                progress[rel] = res
            st = "drive_disconnected" if is_drive_disconnect else res["status"]
            counts[st] = counts.get(st, 0) + 1
            done_count += 1

            if args.dry_run:
                if st in ("found", "embedded", "embedded_synced"):
                    tag_type = "LRC" if res.get("synced") else "PLAIN"
                    extra = (
                        f" -> [{tag_type}] {res.get('matched_artist')} - {res.get('matched_title')} "
                        f"[{res.get('score')}] | {res.get('lyrics_preview', '')[:70]}"
                    )
                else:
                    extra = f" ({res.get('reason') or res.get('error')})"
                print(f"[{done_count}/{len(to_process)}] {rel}: {st}{extra}", flush=True)
            elif done_count % 50 == 0 or done_count == len(to_process):
                elapsed = time.time() - t0
                print(
                    f"Progress: {done_count}/{len(to_process)} ({elapsed:.1f}s) | counts={counts}",
                    flush=True,
                )

            if args.progress_file and not args.dry_run and done_count % 50 == 0:
                with open(args.progress_file, "w", encoding="utf-8") as fp:
                    json.dump(progress, fp, ensure_ascii=False, indent=2)

    if args.progress_file and not args.dry_run:
        with open(args.progress_file, "w", encoding="utf-8") as fp:
            json.dump(progress, fp, ensure_ascii=False, indent=2)

    if args.report_file:
        summary: Dict[str, Any] = {"total_files": len(all_files), "counts": {}, "items": progress}
        for item in progress.values():
            s = item.get("status", "unknown")
            summary["counts"][s] = summary["counts"].get(s, 0) + 1
        with open(args.report_file, "w", encoding="utf-8") as fp:
            json.dump(summary, fp, ensure_ascii=False, indent=2)

    if args.export_updated and not args.dry_run:
        exported = export_updated_files(music_dir, args.export_updated, progress)
        print(f"Exported {exported} updated files to {args.export_updated}", flush=True)

    print("FINAL COUNTS:", counts, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
