"""User's rules: load, validate and apply the options in a rules file (YAML or JSON).

Every option has a default (see DEFAULTS and config/rules.example.yaml). A rules file only needs
the options the user wants to change.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

DEFAULT_GENRES = ["Rock", "Alternative", "Metal", "Punk", "Pop", "Hip Hop", "R&B", "Electronic", "Folk",
                  "Country", "Jazz", "Blues", "Classical", "Reggae", "World", "Soundtrack", "Holiday",
                  "New Age", "Comedy"]

# Ordered: the first pattern that matches a raw genre decides. None = ambiguous or not a genre, so
# the next genre source is tried. Case-insensitive regular expressions.
DEFAULT_GENRE_MAP = [
    [r"christmas|holiday|xmas", "Holiday"],
    [r"soundtrack|film score|\bscore\b|video game|musical|show ?tunes", "Soundtrack"],
    [r"comedy|stand.?up", "Comedy"],
    [r"metal", "Metal"],
    [r"post.?punk", "Alternative"],
    [r"punk|^hardcore$|melodic hardcore", "Punk"],
    [r"trip.?hop", "Electronic"],
    [r"hip.?hop|\brap\b|trap|grime|boom bap", "Hip Hop"],
    [r"r&b|\brnb\b|rhythm (and|&) blues|\bsoul\b|new jack swing|motown|^funk$|disco", "R&B"],
    [r"alternative|indie|grunge|britpop|shoegaze|\bemo\b|post.?rock|math rock", "Alternative"],
    [r"reggae|dancehall|\bdub\b|\bska\b", "Reggae"],
    [r"bluegrass|country", "Country"],
    [r"\bjazz\b|swing|bebop|big band", "Jazz"],
    [r"\bblues\b", "Blues"],
    [r"classical|baroque|opera|orchestral|symphon|chamber", "Classical"],
    [r"k.?pop|j.?pop|synth.?pop|electropop|dance.?pop|^pop$|teen pop", "Pop"],
    [r"electronic|electronica|\belectro\b|house|techno|trance|\bedm\b|dubstep|drum (and|&|n) bass|downtempo|ambient|idm|synthwave|darkwave", "Electronic"],
    [r"new age|meditation|relaxation", "New Age"],
    [r"rock", "Rock"],
    [r"folk|americana|singer.?songwriter", "Folk"],
    [r"world|international|celtic|latin|afrobeat|flamenco|bossa", "World"],
    [r"\bpop\b", "Pop"],
]

DEFAULT_IGNORE = [r"^\d{4}$", r"^\d0s$", r"seen live", r"favou?rite", r"albums i own", r"male vocalists",
                  r"female vocalists", r"^(awesome|beautiful|love|chill)$", r"^instrumental$"]

DEFAULTS = {
    "fill_only": True,
    "artists": {
        "artist_equals_album_artist": False,
        "featured_artists": "title",
        "duo_credits": "keep",
        "spelling": "musicbrainz",
        "spelling_overrides": {},
    },
    "compilations": {
        "album_artist": "Various Artists",
        "track_artist": "performer",
        "set_compilation_flag": True,
    },
    "genres": {
        "enabled": True,
        "one_per_album": True,
        "main_genres": DEFAULT_GENRES,
        "map": DEFAULT_GENRE_MAP,
        "ignore": DEFAULT_IGNORE,
        "sources": ["existing", "musicbrainz", "lastfm_album", "lastfm_artist"],
        "min_lastfm_weight": 10,
        "keep_unmapped_existing": False,
    },
    "year": "fill",
    "matching": {
        "max_distance": 0.25,
        "high_confidence": 0.12,
        "rival_margin": 0.05,
        "auto_apply": "high",
    },
    "files": {
        "organize": True,
        "destination": None,
        "path_template": "{albumartist}/{album}/{disc_track} {title}",
        "mode": "move",
        "id3_version": 3,
        "embed_art": True,
        "art_max_size": 600,
        "move_extras": [".jpg", ".jpeg", ".png", ".gif", ".pdf", ".cue", ".log"],
    },
    "album_overrides": {},
}

CHOICES = {
    ("artists", "featured_artists"): {"title", "keep", "drop"},
    ("artists", "duo_credits"): {"keep", "first"},
    ("artists", "spelling"): {"musicbrainz", "keep"},
    ("compilations", "track_artist"): {"performer", "album_artist"},
    ("year",): {"fill", "original"},
    ("matching", "auto_apply"): {"high", "medium", "none"},
    ("files", "mode"): {"move", "copy"},
    ("files", "id3_version"): {3, 4},
}
OVERRIDE_KEYS = {"albumartist", "artist", "album", "year", "genre", "compilation", "performers_to_comment",
                 "musicbrainz_release", "skip", "why"}


class RulesError(ValueError):
    pass


def _merge(base, extra, path=()):
    for k, v in extra.items():
        if k.startswith("_"):
            continue  # comments in JSON rules files
        if k not in base:
            where = ".".join(path + (k,))
            raise RulesError(f"unknown option '{where}'. Valid here: {', '.join(sorted(base))}")
        if isinstance(base[k], dict) and isinstance(v, dict) and k != "album_overrides" and k != "spelling_overrides":
            _merge(base[k], v, path + (k,))
        else:
            base[k] = v
    return base


def load(path: str | Path | None) -> "Rules":
    data = {}
    if path:
        text = Path(path).read_text()
        if str(path).endswith(".json"):
            data = json.loads(text)
        else:
            import yaml
            data = yaml.safe_load(text) or {}
    cfg = _merge(copy.deepcopy(DEFAULTS), data)
    return Rules(cfg)


class Rules:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        for keys, allowed in CHOICES.items():
            v = cfg
            for k in keys:
                v = v[k]
            if v not in allowed:
                raise RulesError(f"'{'.'.join(keys)}' must be one of {sorted(map(str, allowed))}, not {v!r}")
        for name, ov in cfg["album_overrides"].items():
            bad = set(ov) - OVERRIDE_KEYS
            if bad:
                raise RulesError(f"album_overrides['{name}']: unknown key(s) {sorted(bad)}. Valid: {sorted(OVERRIDE_KEYS)}")
        g = cfg["genres"]
        self.genre_map = []
        for pattern, genre in g["map"]:
            if genre is not None and genre not in g["main_genres"]:
                raise RulesError(f"genres.map sends '{pattern}' to '{genre}', which isn't in genres.main_genres")
            self.genre_map.append((re.compile(pattern, re.I), genre))
        self.ignore = [re.compile(p, re.I) for p in g["ignore"]]
        self.spelling = {k.lower(): v for k, v in cfg["artists"]["spelling_overrides"].items()}

    def __getitem__(self, key):
        return self.cfg[key]

    def map_genre(self, raw: str | None) -> str | None:
        raw = (raw or "").strip()
        if not raw or any(rx.search(raw) for rx in self.ignore):
            return None
        for main in self.cfg["genres"]["main_genres"]:
            if raw.lower() == main.lower():
                return main
        for rx, genre in self.genre_map:
            if rx.search(raw):
                return genre
        return None

    def spell(self, name: str | None) -> str | None:
        if not name:
            return name
        return self.spelling.get(name.lower(), name)

    def override(self, album_key: str) -> dict:
        return self.cfg["album_overrides"].get(album_key, {})
