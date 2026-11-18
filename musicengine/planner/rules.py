"""Rules planner: prompt + request -> MusicPlan, fully offline and deterministic.

It is the default planner (no API key needed), the fallback when an LLM planner
fails, and the mock used in tests. It reads keywords (including a small
multilingual list), decides style, mode, tempo feel and energy arc, cleans up the
section list and records every judgement call as a warning.
"""
from __future__ import annotations

import re
import unicodedata

from ..composer import MusicPlan, Section
from ..styles import DEFAULT_STYLE, STYLES
from ..theory import parse_key

STYLE_KEYWORDS = {
    "cinematic": ["cinematic", "film", "movie", "orchestral", "orchestra", "emotional", "score", "documentary",
                  "inspiring", "inspirational", "dramatic", "strings", "nostalgic", "sentimental"],
    "epic": ["epic", "trailer", "heroic", "battle", "triumphant", "action", "war", "adventure", "victory",
             "glorious", "majestic", "powerful"],
    "lofi": ["lo-fi", "lofi", "lo fi", "chillhop", "study", "studying", "coffee", "mellow", "vinyl", "cozy",
             "dusty", "late night", "chill"],
    "corporate": ["corporate", "business", "product", "presentation", "tech", "startup", "explainer",
                  "professional", "saas", "launch", "motivational", "optimistic", "commercial", "advert", "advertisement"],
    "electronic": ["electronic", "edm", "dance", "house", "techno", "synthwave", "synth", "club", "retro",
                   "80s", "futuristic", "cyberpunk", "electro", "trance"],
    "acoustic": ["acoustic", "folk", "guitar", "organic", "indie", "campfire", "wholesome", "warm", "country",
                 "pop"],
    "tense": ["tense", "tension", "suspense", "suspenseful", "thriller", "horror", "dark", "mystery",
              "mysterious", "scary", "creepy", "ominous", "anxious", "danger", "crime", "investigation",
              "sinister", "eerie"],
    "playful": ["playful", "quirky", "fun", "funny", "comedy", "comedic", "cartoon", "kids", "children",
                "bouncy", "silly", "whimsical", "cute", "ukulele", "goofy", "light-hearted", "lighthearted"],
    "ambient": ["ambient", "atmospheric", "meditation", "meditative", "peaceful", "spa", "sleep", "dreamy",
                "ethereal", "drone", "nature", "yoga", "zen", "serene", "calm", "tranquil"],
    "hiphop": ["hip hop", "hip-hop", "hiphop", "trap", "rap", "808", "urban", "drill", "boom bap"],
    "rock": ["rock", "riff", "punk", "metal", "grunge", "sports", "workout", "gym", "aggressive", "heavy"],
    "jazz": ["jazz", "jazzy", "swing", "smooth", "lounge", "cafe", "bossa", "sax", "saxophone", "noir", "piano bar"],
}

# Minimal multilingual vocabulary -> English keyword (so non-English prompts still work offline).
MULTILINGUAL = {
    # Spanish / Portuguese
    "tranquilo": "calm", "tranquila": "calm", "relajante": "chill", "relaxante": "chill", "épico": "epic",
    "epico": "epic", "épica": "epic", "alegre": "playful", "divertido": "playful", "misterioso": "mysterious",
    "tenso": "tense", "triste": "sad", "corporativo": "corporate", "electrónica": "electronic",
    "eletrônica": "electronic", "suave": "calm", "feliz": "happy", "acústico": "acoustic", "acustica": "acoustic",
    "película": "cinematic", "pelicula": "cinematic", "filme": "cinematic",
    # French
    "calme": "calm", "épique": "epic", "joyeux": "happy", "joyeuse": "happy", "mystérieux": "mysterious",
    "électronique": "electronic", "doux": "calm", "détendu": "chill", "entreprise": "corporate",
    "cinématographique": "cinematic", "suspense": "tense",
    # German
    "ruhig": "calm", "episch": "epic", "fröhlich": "happy", "spannend": "tense", "traurig": "sad",
    "entspannt": "chill", "elektronisch": "electronic", "geheimnisvoll": "mysterious", "verspielt": "playful",
    # Hindi (Devanagari + common romanised)
    "शांत": "calm", "शान्त": "calm", "उत्साह": "upbeat", "उत्साही": "upbeat", "रोमांचक": "tense",
    "डरावना": "tense", "खुश": "happy", "दुखी": "sad", "उदास": "sad", "महाकाव्य": "epic", "भव्य": "epic",
    "मज़ेदार": "playful", "मजेदार": "playful", "आरामदायक": "chill", "संगीत": "",
    "बढ़ता": "builds", "बढ़ती": "builds", "धीरे": "slow", "तेज़": "fast", "तेज": "fast",
    "crece": "builds", "creciente": "builds", "aumenta": "builds", "monte": "builds", "steigert": "builds",
    "lento": "slow", "rápido": "fast", "rapide": "fast", "langsam": "slow", "schnell": "fast",
    "shaant": "calm", "shant": "calm", "khush": "happy", "udaas": "sad", "romanchak": "tense",
    # Japanese
    "落ち着いた": "calm", "穏やか": "calm", "壮大": "epic", "楽しい": "playful", "緊張": "tense", "悲しい": "sad",
    "明るい": "happy", "リラックス": "chill",
}

# Words that name a genre/sound outright count double versus use-case words ("product", "study", "tech").
GENRE_WORDS = {"cinematic", "orchestral", "orchestra", "score", "epic", "trailer", "lo-fi", "lofi", "lo fi",
               "chillhop", "corporate", "electronic", "edm", "house", "techno", "synthwave", "synth", "trance",
               "electro", "acoustic", "folk", "guitar", "country", "tense", "suspense", "thriller", "horror",
               "playful", "quirky", "cartoon", "ukulele", "ambient", "atmospheric", "meditation", "drone",
               "hip hop", "hip-hop", "hiphop", "trap", "808", "boom bap", "rock", "punk", "metal", "grunge",
               "jazz", "jazzy", "swing", "bossa", "saxophone"}

CALM = {"calm", "peaceful", "relaxed", "relaxing", "gentle", "soft", "quiet", "mellow", "chill", "soothing",
        "serene", "tranquil"}
AGGRESSIVE = {"aggressive", "intense", "heavy", "angry", "hard", "loud", "fierce", "violent", "brutal"}
MINOR_WORDS = {"sad", "dark", "melancholic", "melancholy", "somber", "sombre", "moody", "tense", "mysterious",
               "ominous", "sinister", "grief", "lonely"}
MAJOR_WORDS = {"happy", "bright", "uplifting", "joyful", "optimistic", "cheerful", "positive", "hopeful",
               "sunny", "warm"}
SLOW_WORDS = {"slow", "slower", "calm", "relaxed", "relaxing", "gentle", "sleepy", "laid-back", "laid back"}
FAST_WORDS = {"fast", "upbeat", "energetic", "driving", "high energy", "high-energy", "quick", "pumping",
              "hype"}
BUILD_WORDS = ["build", "builds", "building", "build-up", "buildup", "crescendo", "rising", "rises", "grows",
               "growing", "to an", "towards", "climax", "finale"]
FLAT_WORDS = ["steady", "constant", "loop", "looping", "background", "monotonous", "consistent", "even"]

ENERGY_WORDS = [
    (3, ["peak", "climax", "finale", "drop", "explosive", "triumphant", "max", "biggest", "epic"]),
    (2, ["chorus", "energetic", "uplifting", "upbeat", "driving", "intense", "big", "high", "exciting", "full"]),
    (1, ["build", "building", "rising", "verse", "steady", "medium", "groove", "main", "middle", "body"]),
    (0, ["intro", "calm", "soft", "gentle", "quiet", "ambient", "sparse", "opening", "outro", "ending",
         "fade", "reflective", "sad", "low", "start"]),
]

VOCAL_RE = re.compile(r"\b(vocals?|vocalist|singing|singer|sing|sung|lyrics?|choir|rap(ping|per)?|"
                      r"spoken|narrat\w+ in the music|chant\w*|humming|acapella|a cappella)\b", re.I)
REFERENCE_RE = re.compile(r"\b(in the style of|sounds? like|similar to|just like|exactly like|cover of|"
                          r"remake of|version of|copy of|like the song|like the theme)\b", re.I)
QUOTED_RE = re.compile(r"[\"“”'‘’]([^\"“”'‘’]{3,60})[\"“”'‘’]")
BY_ARTIST_RE = re.compile(r"\bby\s+[A-Z][\w'&.-]+(\s+[A-Z][\w'&.-]+)*")
KNOWN_WORKS = ["hans zimmer", "john williams", "taylor swift", "drake", "beatles", "daft punk", "coldplay",
               "ed sheeran", "billie eilish", "eminem", "queen", "michael jackson", "interstellar", "avengers",
               "star wars", "harry potter", "game of thrones", "imagine dragons", "the weeknd", "kanye",
               "beyonce", "beyoncé", "arijit singh", "a.r. rahman", "ar rahman", "bts", "blackpink",
               "lofi girl", "inception", "pirates of the caribbean", "despacito", "shape of you",
               "blinding lights", "bohemian rhapsody", "never gonna give you up", "ludwig göransson", "zimmer"]


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


def detect_language(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "unknown"
    non_ascii = sum(1 for c in letters if ord(c) > 127) / len(letters)
    if any("ऀ" <= c <= "ॿ" for c in letters):
        return "hi"
    if any("぀" <= c <= "ヿ" or "一" <= c <= "鿿" for c in letters):
        return "ja/zh"
    words = set(re.findall(r"[a-zà-ÿ]+", text.lower()))
    if words & {"para", "una", "música", "musica", "con", "que", "el", "la", "y"} and not words & {"the", "and"}:
        return "es/pt"
    if words & {"pour", "une", "avec", "musique", "et", "le", "les"} and not words & {"the", "and"}:
        return "fr"
    if words & {"für", "und", "mit", "eine", "musik", "der", "die", "das"} and not words & {"the", "and"}:
        return "de"
    return "en" if non_ascii < 0.2 else "unknown"


def translate_keywords(text: str) -> tuple[str, list[str]]:
    """Append English equivalents of known non-English words; return (augmented text, matched words)."""
    t = _norm(text)
    hits = [w for w in MULTILINGUAL if w and w in t]
    extra = " ".join(MULTILINGUAL[w] for w in hits if MULTILINGUAL[w])
    return (t + " " + extra).strip(), hits


def has_word(text: str, word: str) -> bool:
    if " " in word or "-" in word or not word.isascii():
        return word in text
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


def score_styles(text: str) -> dict:
    scores = {}
    for style, kws in STYLE_KEYWORDS.items():
        s = sum(2 if k in GENRE_WORDS else 1 for k in kws if has_word(text, k.strip()))
        if s:
            scores[style] = s
    return scores


def mood_energy(mood: str, index: int, n: int) -> int:
    m = _norm(mood)
    m, _ = translate_keywords(m)
    for level, words in ENERGY_WORDS:
        if any(has_word(m, w) for w in words):
            return level
    # unknown wording: rise gently through the sections
    return min(3, round(index * 3 / max(1, n - 1))) if n > 1 else 1


def plan_from_request(req: dict, min_section_gap: float = 1.5, hints: dict | None = None) -> MusicPlan:
    """Build a MusicPlan from a validated request dict. `hints` (from an LLM) may override style/mode/arc."""
    hints = hints or {}
    warnings: list[dict] = []
    prompt = req["prompt"]
    duration = float(req["duration_s"])
    lang = hints.get("language") or detect_language(prompt)
    text, ml_hits = translate_keywords(prompt)
    if hints.get("english_prompt"):
        text = _norm(hints["english_prompt"]) + " " + text
    if lang not in ("en", "unknown") and not hints.get("english_prompt"):
        warnings.append({"code": "PROMPT_LANGUAGE_PARTIAL",
                         "message": f"Prompt looks like '{lang}'. Understood keywords: {ml_hits or 'none'}; "
                                    "unrecognised words were ignored."})

    # --- rights: vocals and references to real songs/artists
    if VOCAL_RE.search(text) or hints.get("asks_for_vocals"):
        warnings.append({"code": "VOCALS_NOT_SUPPORTED",
                         "message": "This engine produces instrumental music only; the request for vocals was ignored."})
    ref = REFERENCE_RE.search(prompt) or BY_ARTIST_RE.search(prompt) or QUOTED_RE.search(prompt)
    known = [k for k in KNOWN_WORKS if k in text]
    if ref or known or hints.get("mentions_real_work"):
        named = hints.get("real_work") or (known[0] if known else (ref.group(0) if ref else ""))
        warnings.append({"code": "REFERENCE_NOT_COPIED",
                         "message": f"The prompt names an existing work or artist ({named.strip()}). Only the broad "
                                    "genre and mood are used; no melody, lyrics, chord sequence, arrangement or sound "
                                    "of that work is reproduced."})

    # --- style
    style = req.get("style") if req.get("style") in STYLES else None
    scores = score_styles(text)
    if hints.get("style") in STYLES and not style:
        style = hints["style"]
    words = set(re.findall(r"[\w'-]+", text))
    contradictory = bool(words & CALM) and bool(words & AGGRESSIVE) or bool(hints.get("contradictory"))
    if contradictory:
        warnings.append({"code": "PROMPT_CONTRADICTORY",
                         "message": "The prompt asks for both calm and aggressive qualities. Interpreted as restrained "
                                    "intensity: a dark, steady pulse at moderate energy that never fully explodes."})
        style = style or "tense"
    if not style:
        if scores:
            order = {s: min((text.find(k) for k in STYLE_KEYWORDS[s] if has_word(text, k.strip())), default=999)
                     for s in scores}
            style = max(scores, key=lambda s: (scores[s], -order[s]))
        else:
            style = DEFAULT_STYLE
            warnings.append({"code": "STYLE_DEFAULTED",
                             "message": f"No recognisable genre or mood words; used the default '{DEFAULT_STYLE}' style."})
    st = STYLES[style]

    # --- key / mode
    scale = st.scale
    tonic = st.tonic_pc
    mode_hint = hints.get("mode")
    if words & MINOR_WORDS or mode_hint == "minor":
        scale = "minor" if scale in ("major",) else scale
    if words & MAJOR_WORDS or mode_hint == "major":
        scale = "major" if scale in ("minor",) else scale
    if req.get("key"):
        parsed = parse_key(req["key"])
        if parsed:
            tonic, mode = parsed
            scale = "harmonic_minor" if mode == "minor" and st.scale == "harmonic_minor" else mode
        else:
            warnings.append({"code": "KEY_NOT_UNDERSTOOD",
                             "message": f"Could not parse key '{req['key']}'; used the style default."})

    # --- tempo feel
    bpm_scale = 1.0
    if any(has_word(text, w) for w in SLOW_WORDS) or hints.get("tempo_feel") == "slow":
        bpm_scale *= 0.9
    if any(has_word(text, w) for w in FAST_WORDS) or hints.get("tempo_feel") == "fast":
        bpm_scale *= 1.1
    if contradictory:
        bpm_scale = 1.0

    # --- sections
    sections = clean_sections(req.get("sections") or [], duration, min_section_gap, warnings)
    if not sections:
        arc = hints.get("arc")
        if not arc:
            if any(has_word(text, w) for w in BUILD_WORDS):
                arc = "build"
            elif st.flat_energy or any(has_word(text, w) for w in FLAT_WORDS) or req.get("loopable"):
                arc = "flat"
            else:
                arc = "arc"
        energetic = any(has_word(text, w) for w in FAST_WORDS) or style in ("rock", "electronic", "epic")
        if contradictory:
            sections = [Section(0.0, 1, "restrained intensity")]
        elif duration < 12 or arc == "flat":
            sections = [Section(0.0, 2 if energetic and not st.flat_energy else 1, "steady")]
        elif arc == "build":
            sections = [Section(0.0, 0, "intro"), Section(duration * 0.3, 1, "build-up"),
                        Section(duration * 0.62, 3 if energetic or style in ("cinematic", "epic") else 2, "peak")]
        else:
            sections = [Section(0.0, 0, "intro"), Section(duration * 0.2, 1, "main"),
                        Section(duration * 0.55, 2, "lift")]
    if contradictory:
        for s in sections:
            s.energy = min(s.energy, 1)

    plan = MusicPlan(style=style, duration_s=duration, tonic_pc=tonic, scale=scale, sections=sections,
                     seed=int(req.get("seed") if req.get("seed") is not None else 0),
                     bpm=req.get("tempo_bpm"), bpm_scale=bpm_scale, loopable=bool(req.get("loopable")),
                     stem_seeds=dict(req.get("stem_seeds") or {}), warnings=warnings)
    plan.language = lang  # type: ignore[attr-defined]
    return plan


def clean_sections(raw: list, duration: float, min_gap: float, warnings: list) -> list[Section]:
    """Sort, drop sections past the end, merge sections closer than min_gap, ensure one starts at 0."""
    items = sorted(({"start_s": float(s.get("start_s", 0)), "mood": s.get("mood", "")} for s in raw),
                   key=lambda s: s["start_s"])
    kept = []
    for s in items:
        if s["start_s"] < 0:
            s["start_s"] = 0.0
        if s["start_s"] >= duration - 0.25:
            warnings.append({"code": "SECTION_AFTER_END",
                             "message": f"Section '{s['mood']}' at {s['start_s']:g}s starts after the track ends "
                                        f"({duration:g}s) and was ignored."})
            continue
        if kept and s["start_s"] - kept[-1]["start_s"] < min_gap:
            warnings.append({"code": "SECTIONS_TOO_CLOSE",
                             "message": f"Sections at {kept[-1]['start_s']:g}s and {s['start_s']:g}s are less than "
                                        f"{min_gap:g}s apart; merged into one section using the later mood "
                                        f"('{s['mood']}')."})
            kept[-1]["mood"] = s["mood"]
            continue
        kept.append(s)
    if not kept:
        return []
    n = len(kept)
    out = [Section(k["start_s"], mood_energy(k["mood"], i, n), k["mood"], requested_start_s=k["start_s"])
           for i, k in enumerate(kept)]
    if out[0].start_s > 0:
        out.insert(0, Section(0.0, max(0, out[0].energy - 1), "intro (implicit)", requested_start_s=0.0))
    return out
