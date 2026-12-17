"""Wissensbasis auf der Platte: Ort, Metadaten, Prüfungen, Prompt-Text.

Reine Dateilogik ohne FastAPI/DB, damit sie leicht testbar bleibt.

Jede Wissensbasis-Datei kann oben einen kleinen Kopfbereich tragen, den das
Team im Editor pflegt und der NICHT an das Sprachmodell geht:

    ---
    verantwortlich: Studienbüro WiSo
    pruefen_bis: 2027-03-31
    ---
    # Titel
    ...
"""

from __future__ import annotations

import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

# Automatisch erzeugte Dateien (Crawler auf der VM). Sie sind im Editor nur
# lesbar und werden nicht mehr an WiSdom gegeben, wenn sie zu alt sind –
# lieber gar keine Info als ein Mensaplan von letzter Woche.
AUTO_FILES = {
    "mensa-woche.md": "Mensa diese Woche",
    "wetter-heute.md": "Wetter heute",
    "oepnv-heute.md": "ÖPNV heute",
    "fau-aktuell.md": "FAU Aktuell",
}
AUTO_MAX_AGE_HOURS = int(os.getenv("KB_AUTO_MAX_AGE_HOURS", "48"))
# Verhalten von WiSdom (System-Prompt, Zusatzregeln). Liegen im Wissensbasis-Ordner
# unter _wisdom/, gehören aber NICHT zur Faktenbasis; main.py baut sie in den Prompt.
BEHAVIOR_FILES = {
    "_wisdom/system-prompt.md": "System-Prompt: Persönlichkeit, Ton, Grenzen",
    "_wisdom/regeln.md": "Zusatzregeln für bestimmte Themen",
}
BEHAVIOR_MIN_CHARS = {"_wisdom/system-prompt.md": 500, "_wisdom/regeln.md": 0}
SOON_DAYS = 30
LARGE_FILE_CHARS = 25_000
META_KEYS = ("verantwortlich", "pruefen_bis")

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_SOURCE_RE = re.compile(r"^\s*[-*]?\s*\**(?:Quelle|Website|Webseite|Offizielle Seite)\**\s*:?\**:?\s*(?:<)?(https?://[^\s>)\]]+)", re.I | re.M)
_URL_RE = re.compile(r"https?://[^\s)>\]}\"'`]+", re.I)
# Platzhalter in GROSSBUCHSTABEN wie [LINK ZUR SEITE] – nicht normale Links [Text](url).
_PLACEHOLDER_RE = re.compile(
    r"\[(?:LINK|TODO|XXX|PLATZHALTER|EINFÜGEN|EINFUEGEN|NAME|DATUM)\b[^\]]*\](?!\()"
    r"|\bTODO\b|\bXXX\b|(?i:lorem ipsum)"
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


# ── Ort ──────────────────────────────────────────────────────────────────────

def kb_dir() -> Optional[Path]:
    """Wo liegt die Wissensbasis? WISDOM_KB_DIR gewinnt (Betrieb auf der VM,
    außerhalb des Git-Checkouts), sonst die bekannten Orte im Repo/Container."""
    env = os.getenv("WISDOM_KB_DIR", "").strip()
    candidates = [Path(env)] if env else []
    candidates += [
        Path(__file__).parent.parent / "knowledge_base",
        Path("/knowledge_base"),
        Path("/app/knowledge_base"),
    ]
    for d in candidates:
        if d.is_dir():
            return d
    return None


def md_files(base: Path) -> list[Path]:
    return sorted(
        (p for p in base.glob("**/*.md") if not any(part.startswith((".", "_")) for part in p.relative_to(base).parts)),
        key=lambda p: str(p.relative_to(base)).lower(),
    )


def rel(base: Path, path: Path) -> str:
    return path.relative_to(base).as_posix()


def safe_path(base: Path, relative: str) -> Path:
    """Relativen Pfad prüfen: nur .md, keine versteckten Teile, im KB-Ordner."""
    relative = (relative or "").strip().replace("\\", "/").lstrip("/")
    if relative in BEHAVIOR_FILES:
        return (base / relative).resolve()
    if not relative.endswith(".md"):
        raise ValueError("Nur Markdown-Dateien (.md) sind erlaubt.")
    parts = relative.split("/")
    if any(not p or p.startswith((".", "_")) or p == ".." for p in parts):
        raise ValueError("Ungültiger Dateipfad.")
    target = (base / relative).resolve()
    target.relative_to(base.resolve())  # ValueError bei Ausbruch
    return target


def folders(base: Path) -> list[str]:
    out = sorted(
        rel(base, p) for p in base.glob("**/") if p != base
        and not any(part.startswith((".", "_")) for part in p.relative_to(base).parts)
    )
    return [""] + out


def slugify(text: str) -> str:
    text = text.replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    text = text.replace("Ä", "ae").replace("Ö", "oe").replace("Ü", "ue")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return _SLUG_RE.sub("-", text.lower()).strip("-")[:60] or "neue-datei"


def is_behavior(relative: str) -> bool:
    return relative in BEHAVIOR_FILES


def ensure_behavior_files(base: Path, defaults: dict) -> None:
    """Fehlende Verhaltens-Dateien einmalig mit dem Startstand aus dem Repo anlegen."""
    for relative, text in defaults.items():
        target = base / relative
        if not target.exists() and text:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def behavior_body(base: Optional[Path], relative: str, overrides: Optional[dict] = None) -> Optional[str]:
    """Text einer Verhaltens-Datei (Entwurf aus overrides gewinnt) oder None."""
    if overrides and relative in overrides and overrides[relative] is not None:
        return parse(overrides[relative])[1].strip()
    if not base:
        return None
    try:
        return parse((base / relative).read_text(encoding="utf-8"))[1].strip()
    except OSError:
        return None


def is_auto(relative: str) -> bool:
    return "/" not in relative and relative in AUTO_FILES


# ── Kopfbereich ──────────────────────────────────────────────────────────────

def parse(text: str) -> tuple[dict, str]:
    """(Metadaten, Inhalt ohne Kopfbereich)."""
    text = text or ""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip()
    return meta, text[match.end():]


def compose(meta: dict, body: str) -> str:
    lines = [f"{k}: {str(meta.get(k) or '').strip()}" for k in META_KEYS if str(meta.get(k) or "").strip()]
    extra = [f"{k}: {v}" for k, v in meta.items() if k not in META_KEYS and str(v).strip()]
    body = (body or "").replace("\r\n", "\n").lstrip("\n")
    if not body.endswith("\n"):
        body += "\n"
    if not lines and not extra:
        return body
    return "---\n" + "\n".join(lines + extra) + "\n---\n" + body


def parse_date(value: str) -> Optional[date]:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"„{value}“ ist kein gültiges Datum (erwartet z. B. 2027-03-31).")


def title_of(body: str, fallback: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def source_url(body: str) -> Optional[str]:
    match = _SOURCE_RE.search(body or "")
    return match.group(1).rstrip(".,;:") if match else None


def urls(body: str) -> list[str]:
    seen = []
    for match in _URL_RE.finditer(body or ""):
        url = match.group(0).rstrip(".,;:!?*")
        if url not in seen:
            seen.append(url)
    return seen


# ── Termine im Text ──────────────────────────────────────────────────────────
# Der Editor zeigt, welche Daten im Text erkannt wurden. So sieht das Team, ob
# das „Prüfen bis“-Datum zu den Terminen passt – und was übersehen wurde.

_MONTHS = {
    "januar": 1, "jan": 1, "jänner": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9, "oktober": 10, "okt": 10, "november": 11, "nov": 11,
    "dezember": 12, "dez": 12,
}
_MONTH_ALT = "|".join(sorted((re.escape(m) for m in _MONTHS), key=len, reverse=True))
_YEAR = r"(?P<y>(?:19|20)\d{2}|\d{2})"
_DATE_PATTERNS = [
    # 2027-03-31
    ("iso", re.compile(r"(?<![\d.])(?P<y>20\d{2})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?![\d-])")),
    # 31.03.2027 / 31.3.27
    ("num", re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.\s?(?P<m>\d{1,2})\.\s?" + _YEAR + r"(?![\d.]\d)")),
    # 15. März 2027
    ("txt", re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.\s*(?P<mn>" + _MONTH_ALT + r")\.?\s+(?P<y>(?:19|20)\d{2})(?!\d)", re.I)),
    # März 2027 (ohne Tag → Monatsende)
    ("monat", re.compile(r"\b(?P<mn>" + _MONTH_ALT + r")\.?\s+(?P<y>(?:19|20)\d{2})(?!\d)", re.I)),
    # 15.03. (ohne Jahr)
    ("num-ohne-jahr", re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?!\s?\d)")),
    # 15. März (ohne Jahr)
    ("txt-ohne-jahr", re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.\s*(?P<mn>" + _MONTH_ALT + r")\b\.?(?!\s*(?:19|20)\d{2})", re.I)),
]
# WS 2026/27, Wintersemester 2026/2027, SoSe 2027, SS 27, Sommersemester 2027
_SEMESTER_RE = re.compile(
    r"\b(?P<kind>WiSe|WS|Wintersemester|SoSe|SS|Sommersemester)\s*(?P<y>(?:20)?\d{2})(?:\s*/\s*(?:20)?\d{2})?\b"
)
_RANGE_TAIL_RE = re.compile(r"\s*(?:–|—|-|bis)\s*\d{1,2}\.\s*(?:\d{1,2}\.|(?:" + _MONTH_ALT + r")\.?)\s*(?P<y>(?:19|20)\d{2}|\d{2})(?!\d)", re.I)
_NOT_A_DATE_BEFORE = re.compile(r"(?:Kapitel|Kap\.|Abschnitt|Abs\.|§|Nr\.|Version|Punkt|Schritt|Folie|Seite|S\.)\s*$", re.I)
# „Stand: …“, „Gecrawlt am …“ usw. sind keine Termine, sondern Angaben zum Datenstand.
_STAND_BEFORE = re.compile(
    r"(?:Stand|Gecrawlt|Kuratiert|Erstellt|Veröffentlicht|geprüft|abgerufen|aktualisiert|übernommen|"
    r"Letzte Änderung|zuletzt|zugegriffen)\b[^\n]{0,40}$", re.I)
HISTORIC_DAYS = 730  # ältere Daten sind eher Geschichte („seit 2019“) als Fristen


def _year(raw: str) -> int:
    y = int(raw)
    return 2000 + y if y < 100 else y


def _month_end(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def find_dates(body: str, today: Optional[date] = None) -> list[dict]:
    """Alle erkannten Daten im Text, sortiert. Daten ohne Jahr stehen am Ende.

    Jeder Eintrag: text, datum (ISO oder None), ohne_jahr, art, status
    (vorbei | bald | spaeter | ohne-jahr), historisch.
    """
    today = today or date.today()
    text = body or ""
    # URLs und Code ausblenden (gleiche Länge, damit Positionen stimmen).
    text = _URL_RE.sub(lambda m: " " * len(m.group(0)), text)
    taken: list[tuple[int, int]] = []
    found: list[dict] = []

    def free(a, b):
        return all(b <= s or a >= e for s, e in taken)

    def add(a, b, raw, when, art, ohne_jahr=False):
        taken.append((a, b))
        line_start = text.rfind("\n", 0, a) + 1
        if _STAND_BEFORE.search(text[max(line_start, a - 60):a]):
            art, ohne_jahr = "stand", False
        found.append({"text": raw.strip(), "datum": when.isoformat() if when else None,
                      "ohne_jahr": ohne_jahr, "art": art})

    for art, rx in _DATE_PATTERNS:
        for m in rx.finditer(text):
            a, b = m.span()
            if not free(a, b):
                continue
            if art.startswith("num") and _NOT_A_DATE_BEFORE.search(text[max(0, a - 12):a]):
                continue
            g = m.groupdict()
            month = int(g["m"]) if g.get("m") else _MONTHS.get((g.get("mn") or "").lower().rstrip("."))
            if not month or not 1 <= month <= 12:
                continue
            if art.endswith("ohne-jahr"):
                # „01.04.–15.04.2027“: Jahr vom Ende des Zeitraums übernehmen.
                tail = _RANGE_TAIL_RE.match(text, b)
                if tail:
                    try:
                        add(a, b, m.group(0), date(_year(tail.group("y")), month, int(g["d"])), art.replace("-ohne-jahr", ""))
                    except ValueError:
                        pass
                    continue
                try:
                    date(2000, month, int(g["d"]))  # Schaltjahr erlaubt 29.02.
                except ValueError:
                    continue
                add(a, b, m.group(0), None, art, ohne_jahr=True)
                continue
            try:
                y = _year(g["y"])
                when = _month_end(y, month) if art == "monat" else date(y, month, int(g["d"]))
            except ValueError:
                continue
            add(a, b, m.group(0), when, art)
    for m in _SEMESTER_RE.finditer(text):
        a, b = m.span()
        if not free(a, b):
            continue
        y = _year(m.group("y"))
        winter = m.group("kind").lower().startswith("w")
        when = date(y + 1, 3, 31) if winter else date(y, 9, 30)  # Semesterende
        add(a, b, m.group(0), when, "semester")

    soon = today + timedelta(days=SOON_DAYS)
    seen, out = set(), []
    for item in found:
        key = (item["text"], item["datum"])
        if key in seen:
            continue
        seen.add(key)
        if item["art"] == "stand":
            item["status"], item["historisch"] = "stand", False
        elif item["ohne_jahr"]:
            item["status"], item["historisch"] = "ohne-jahr", False
        else:
            d = date.fromisoformat(item["datum"])
            item["status"] = "vorbei" if d < today else "bald" if d <= soon else "spaeter"
            item["historisch"] = d < today - timedelta(days=HISTORIC_DAYS)
        out.append(item)
    out.sort(key=lambda i: (i["datum"] is None, i["datum"] or "", i["text"]))
    return out


def date_summary(body: str, meta: Optional[dict] = None, today: Optional[date] = None) -> dict:
    """Erkannte Termine plus Auswertung für Editor und Wochenübersicht."""
    today = today or date.today()
    items = find_dates(body, today)
    relevant = [i for i in items if i["datum"] and not i["historisch"] and i["status"] != "stand"]
    last = max((i["datum"] for i in relevant), default=None)
    # Semesterangaben („WS 2026/27“) sind keine Fristen – für den Prüfdatum-Vorschlag
    # zählen nur konkrete Daten.
    concrete = max((i["datum"] for i in relevant if i["art"] != "semester"), default=None)
    now = today.isoformat()
    try:
        due = parse_date((meta or {}).get("pruefen_bis", ""))
    except ValueError:
        due = None
    return {
        "termine": items,
        "letzter": last,
        "letzter_konkret": concrete,
        "alle_vorbei": bool(relevant) and last < now,
        "vorschlag": concrete if concrete and concrete >= now else None,
        "pruefen_nach_letztem": bool(due and concrete and concrete >= now and due.isoformat() > concrete),
        "ohne_jahr": sum(1 for i in items if i["ohne_jahr"]),
    }


# ── Ähnliche Dateien ─────────────────────────────────────────────────────────
# Damit dieselbe Info nicht zweimal in der Wissensbasis landet: Für kurze oder
# neue Dateien schlägt der Editor bestehende Dateien zum gleichen Thema vor.

SHORT_FILE_LINES = 10
_WORD_RE = re.compile(r"[a-zäöüß]{5,}", re.I)
_STOPWORDS = {
    "werden", "wurde", "haben", "nicht", "diese", "dieser", "dieses", "einen", "einer", "eines", "sowie",
    "durch", "unter", "allem", "immer", "wenn", "dann", "kann", "können", "müssen", "sollte", "sollen",
    "auch", "oder", "über", "nach", "ihrer", "ihren", "deine", "deinen", "deiner", "bitte", "findest",
    "quelle", "https", "stand", "gecrawlt", "verantwortlich", "pruefen", "prüfen", "studierende",
    "studium", "informationen", "weitere", "beispiel", "zwischen", "jeweils", "außerdem", "erstsemester",
}


def _terms(text: str) -> set:
    text = _URL_RE.sub(" ", text or "")
    return {w.lower() for w in _WORD_RE.findall(text)} - _STOPWORDS


def content_lines(body: str) -> int:
    return sum(1 for line in (body or "").splitlines() if line.strip() and not line.startswith("#"))


def similar_files(base: Path, body: str, exclude: str = "", limit: int = 3) -> list[dict]:
    """Bestehende Dateien, die viele seltene Wörter mit dem Text teilen.

    Seltene Wörter (z. B. „Rücktritt“, „Krankmeldung“) zählen mehr als solche,
    die in fast jeder Datei vorkommen (z. B. „Campo“, „Anmeldung“). Gleicher
    Titel zählt als sicherer Treffer.
    """
    import math
    mine = _terms(body)
    if len(mine) < 3:
        return []
    title = title_of(body, "").strip().lower()
    docs = []
    for path in md_files(base):
        relative = rel(base, path)
        if relative == exclude or is_auto(relative):
            continue
        try:
            _, other = parse(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        docs.append((relative, title_of(other, path.stem), _terms(other)))
    if not docs:
        return []
    df = {}
    for _, _, terms in docs:
        for t in terms & mine:
            df[t] = df.get(t, 0) + 1
    idf = {t: math.log((len(docs) + 1) / (df.get(t, 0) + 1)) + 0.1 for t in mine}
    total = sum(idf.values())
    scored = []
    for relative, other_title, terms in docs:
        shared = mine & terms
        score = sum(idf[t] for t in shared) / total
        if title and other_title.strip().lower() == title:
            score = 1.0  # gleicher Titel: fast sicher doppelt
        if len(shared) >= 3 and score >= 0.45:
            top = sorted(shared, key=lambda t: idf[t], reverse=True)[:5]
            scored.append({"pfad": relative, "titel": other_title, "anteil": round(min(score, 1.0), 2), "gemeinsam": top})
    scored.sort(key=lambda i: i["anteil"], reverse=True)
    return scored[:limit]


def is_public_url(url: str) -> bool:
    """Nur http(s)-Adressen, deren Server im öffentlichen Internet liegt.

    Link-Check und Quellen-Wächter rufen Adressen aus der Wissensbasis auf. Ohne
    diese Prüfung könnte ein Eintrag wie http://localhost:8001/… oder eine interne
    Adresse den Server dazu bringen, Dienste im eigenen Netz abzufragen.
    """
    import ipaddress
    import socket
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (OSError, ValueError):
        return False
    return all(ipaddress.ip_address(info[4][0]).is_global for info in infos)


# ── Status & Prüfungen ───────────────────────────────────────────────────────

def review_status(meta: dict, today: Optional[date] = None) -> str:
    """ok | bald | abgelaufen | kein-datum | ungueltig"""
    today = today or date.today()
    try:
        due = parse_date(meta.get("pruefen_bis", ""))
    except ValueError:
        return "ungueltig"
    if due is None:
        return "kein-datum"
    if due < today:
        return "abgelaufen"
    if due <= today + timedelta(days=SOON_DAYS):
        return "bald"
    return "ok"


def auto_is_fresh(path: Path, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now()
    try:
        age = now - datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return False
    return age <= timedelta(hours=AUTO_MAX_AGE_HOURS)


def check(meta: dict, body: str, today: Optional[date] = None, relative: str = "", base: Optional[Path] = None) -> list[dict]:
    """Prüfungen beim Speichern. level=fehler blockiert, hinweis nicht."""
    today = today or date.today()
    issues: list[dict] = []

    def add(level, text):
        issues.append({"level": level, "text": text})

    if is_behavior(relative):
        minimum = BEHAVIOR_MIN_CHARS.get(relative, 0)
        if minimum and len((body or "").strip()) < minimum:
            add("fehler", f"Der System-Prompt ist zu kurz (unter {minimum} Zeichen) – vermutlich wurde versehentlich zu viel gelöscht.")
        placeholders = sorted({m.group(0) for m in _PLACEHOLDER_RE.finditer(body or "")})
        if placeholders:
            add("hinweis", "Platzhalter gefunden: " + ", ".join(placeholders[:5]))
        return issues

    if len((body or "").strip()) < 20:
        add("fehler", "Die Datei ist (fast) leer. Zum Entfernen bitte „Löschen“ verwenden.")
    try:
        due = parse_date(meta.get("pruefen_bis", ""))
    except ValueError as e:
        add("fehler", str(e))
        due = None
    else:
        if due is None:
            add("hinweis", "Kein „Prüfen bis“-Datum gesetzt – niemand wird erinnert, wenn die Infos veralten.")
        elif due < today:
            add("hinweis", f"Das „Prüfen bis“-Datum ({due:%d.%m.%Y}) liegt in der Vergangenheit.")
    dates = date_summary(body, meta, today)
    if dates["alle_vorbei"]:
        add("hinweis", f"Alle erkannten Termine in dieser Datei liegen in der Vergangenheit (letzter: {date.fromisoformat(dates['letzter']):%d.%m.%Y}). Ist der Inhalt noch aktuell?")
    elif dates["pruefen_nach_letztem"]:
        add("hinweis", f"Das „Prüfen bis“-Datum liegt nach dem letzten Termin im Text ({date.fromisoformat(dates['letzter_konkret']):%d.%m.%Y}). Danach stehen hier nur noch vergangene Termine – früher prüfen?")
    if not (meta.get("verantwortlich") or "").strip():
        add("hinweis", "Keine verantwortliche Person/Stelle eingetragen.")
    if not any(line.startswith("# ") for line in (body or "").splitlines()):
        add("hinweis", "Keine Überschrift (Zeile mit „# “ am Anfang) – die erste Überschrift ist der Titel.")
    placeholders = sorted({m.group(0) for m in _PLACEHOLDER_RE.finditer(body or "")})
    if placeholders:
        add("hinweis", "Platzhalter gefunden: " + ", ".join(placeholders[:5]))
    if not source_url(body):
        add("hinweis", "Keine Zeile „Quelle: https://…“ – der nächtliche Check kann Änderungen an der offiziellen Seite dann nicht melden.")
    lines = content_lines(body)
    if base is not None and lines < SHORT_FILE_LINES:
        similar = similar_files(base, body, exclude=relative)
        if similar:
            names = ", ".join(f"„{i['titel']}“" for i in similar)
            add("hinweis", f"Kurze Datei ({lines} Zeilen). Zum selben Thema gibt es schon: {names}. Passt der Inhalt vielleicht dort hinein? Doppelte Infos veralten leicht an einer der beiden Stellen.")
    if len(body or "") > LARGE_FILE_CHARS:
        add("hinweis", f"Sehr lange Datei ({len(body):,} Zeichen). Jede Anfrage schickt die ganze Wissensbasis mit – lange Dateien kosten bei jedem Chat Geld.".replace(",", "."))
    return issues


# ── Prompt ───────────────────────────────────────────────────────────────────

def prompt_content(base: Path, overrides: Optional[dict] = None, now: Optional[datetime] = None) -> tuple[str, list[str]]:
    """Text, der an WiSdom geht, plus Liste übersprungener Auto-Dateien.

    overrides: {relativer_pfad: voller_dateitext | None} für Probe-Antworten mit
    ungespeichertem Entwurf (None = Datei weglassen).
    """
    overrides = overrides or {}
    parts, skipped = [], []
    seen = set()
    for path in md_files(base):
        relative = rel(base, path)
        seen.add(relative)
        if relative in overrides:
            text = overrides[relative]
            if text is None:
                continue
        else:
            if is_auto(relative) and not auto_is_fresh(path, now):
                skipped.append(relative)
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except Exception:
                continue
        meta, body = parse(text)
        if body.strip():
            parts.append(_overdue_note(meta, now) + body.strip())
    for relative, text in overrides.items():
        if relative not in seen and text and not is_behavior(relative):
            _, body = parse(text)
            if body.strip():
                parts.append(body.strip())
    return "\n\n---\n\n".join(parts), skipped


def _overdue_note(meta: dict, now: Optional[datetime] = None) -> str:
    """Sicherheitsnetz: Ist „Prüfen bis“ überschritten, erfährt das auch WiSdom –
    damit alte Termine nicht als aktuell ausgegeben werden, wenn das Team die
    Prüfung verpasst hat."""
    today = (now or datetime.now()).date()
    if review_status(meta, today) != "abgelaufen":
        return ""
    due = parse_date(meta.get("pruefen_bis", ""))
    return (
        f"> Hinweis für WiSdom: Die folgenden Angaben hätten bis {due:%d.%m.%Y} geprüft werden "
        "sollen und sind möglicherweise veraltet. Nenne Termine, Fristen und Beträge daraus nur "
        "mit diesem Hinweis und verweise auf die offizielle Quelle bzw. Anlaufstelle.\n\n"
    )


def due_overview(base: Path, today: Optional[date] = None, soon_days: int = 14) -> dict:
    """Überfällige und bald fällige Dateien (für die Wochenübersicht)."""
    today = today or date.today()
    out = {"abgelaufen": [], "bald": [], "termine_vorbei": []}
    for path in md_files(base):
        relative = rel(base, path)
        if is_auto(relative):
            continue
        meta, body = parse(path.read_text(encoding="utf-8", errors="replace"))
        try:
            due = parse_date(meta.get("pruefen_bis", ""))
        except ValueError:
            due = None
        item = {"titel": title_of(body, path.stem), "pfad": relative,
                "pruefen_bis": due.isoformat() if due else "",
                "verantwortlich": meta.get("verantwortlich", "")}
        if due and due < today:
            out["abgelaufen"].append(item)
            continue
        if due and due <= today + timedelta(days=soon_days):
            out["bald"].append(item)
            continue
        # Zweites Netz: Prüfdatum noch nicht erreicht, aber alle Termine im Text vorbei.
        dates = date_summary(body, meta, today)
        if dates["alle_vorbei"]:
            out["termine_vorbei"].append({**item, "letzter_termin": dates["letzter"]})
    for key in ("abgelaufen", "bald"):
        out[key].sort(key=lambda i: i["pruefen_bis"])
    out["termine_vorbei"].sort(key=lambda i: i["letzter_termin"])
    return out


def signature(base: Path) -> tuple:
    """Ändert sich, sobald eine Datei geändert wird oder eine Auto-Datei veraltet."""
    out = []
    for path in md_files(base):
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            continue
        relative = rel(base, path)
        fresh = auto_is_fresh(path) if is_auto(relative) else True
        out.append((relative, mtime, fresh))
    # Täglich neu laden, damit „Prüfen bis“-Hinweise ohne Dateiänderung greifen.
    out.append(("__datum__", date.today().isoformat(), True))
    return tuple(out)


def describe(base: Path, path: Path, today: Optional[date] = None) -> dict:
    relative = rel(base, path)
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse(text)
    stat = path.stat()
    if is_behavior(relative):
        return {"path": relative, "folder": "_wisdom", "title": BEHAVIOR_FILES[relative], "auto": False,
                "behavior": True, "chars": len(body), "mtime": stat.st_mtime, "verantwortlich": "",
                "pruefen_bis": "", "quelle": None, "status": "verhalten"}
    auto = is_auto(relative)
    info = {
        "path": relative,
        "folder": relative.rsplit("/", 1)[0] if "/" in relative else "",
        "title": AUTO_FILES.get(relative) if auto else title_of(body, path.stem),
        "auto": auto,
        "chars": len(body),
        "mtime": stat.st_mtime,
        "verantwortlich": meta.get("verantwortlich", ""),
        "pruefen_bis": meta.get("pruefen_bis", ""),
        "quelle": source_url(body),
        "behavior": False,
    }
    if auto:
        info["status"] = "auto-aktuell" if auto_is_fresh(path) else "auto-veraltet"
    else:
        info["status"] = review_status(meta, today)
    return info
