"""
Genera una tarjeta estilo OP.GG (lol-card.svg) con tu perfil de League of
Legends y la muestra en tu README.md entre los marcadores:

    <!--LOL_START-->
    <!--LOL_END-->

Lee tu configuración de config.json y la API key de la variable
de entorno RIOT_API_KEY (el "secret" de GitHub).
"""
import base64
import io
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

import requests

try:  # opcional: hace la tarjeta mucho más ligera
    from PIL import Image
except ImportError:
    Image = None

# region -> (servidor de la liga, ruta para la cuenta, ruta para las partidas)
REGIONS = {
    "LAN": ("la1", "americas", "americas"),
    "LAS": ("la2", "americas", "americas"),
    "NA": ("na1", "americas", "americas"),
    "BR": ("br1", "americas", "americas"),
    "OCE": ("oc1", "americas", "sea"),
    "EUW": ("euw1", "europe", "europe"),
    "EUNE": ("eun1", "europe", "europe"),
    "TR": ("tr1", "europe", "europe"),
    "RU": ("ru", "europe", "europe"),
    "KR": ("kr", "asia", "asia"),
    "JP": ("jp1", "asia", "asia"),
}

# Modos de juego (queueId -> nombre que se muestra)
QUEUE_NAMES = {
    400: "Normal",
    420: "Solo/Dúo",
    430: "Normal a ciegas",
    440: "Clasif. flexible",
    450: "ARAM",
    480: "Modo rápido",
    490: "Partida rápida",
    700: "Clash",
    900: "URF",
    1900: "URF",
    2400: "ARAM: Caos",
}
SKIP_QUEUES = {1700, 1710}  # Arena: no usa equipos de 5

TIERS_ES = {
    "IRON": "Hierro",
    "BRONZE": "Bronce",
    "SILVER": "Plata",
    "GOLD": "Oro",
    "PLATINUM": "Platino",
    "EMERALD": "Esmeralda",
    "DIAMOND": "Diamante",
    "MASTER": "Maestro",
    "GRANDMASTER": "Gran Maestro",
    "CHALLENGER": "Retador",
}
TIERS_EN = {es.lower(): en.lower() for en, es in TIERS_ES.items()}

ROMAN_TO_NUM = {"I": "1", "II": "2", "III": "3", "IV": "4"}
APEX = {"MASTER", "GRANDMASTER", "CHALLENGER"}  # no tienen división
MULTIKILLS = {2: "Asesinato doble", 3: "Asesinato triple", 4: "Cuádruple", 5: "¡PENTAKILL!"}
ROLES = [("TOP", "TOP"), ("JUNGLE", "JG"), ("MIDDLE", "MID"), ("BOTTOM", "ADC"), ("UTILITY", "SUP")]
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
MX_TZ = timezone(timedelta(hours=-6))

DD = "https://ddragon.leagueoflegends.com"
CREST_URL = (
    "https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-static-assets/"
    "global/default/images/ranked-emblem/emblem-{tier}.png"
)
ICON_FIXES = {"FiddleSticks": "Fiddlesticks"}
CARD_FILE = "lol-card.svg"

# Colores
BG, PANEL, HEAD, LINE = "#1c1c1f", "#31313c", "#282830", "#424254"
TXT, MUTED, BLUE, RED, TEAL = "#f7f7f9", "#9e9eb1", "#5383e8", "#e84057", "#00bba3"


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def warn(msg):
    print(f"::warning::{msg}")


def load_config():
    try:
        with open("config.json", encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        fail("No encuentro config.json en la raíz del repo.")
    except json.JSONDecodeError as e:
        fail(f"config.json tiene un error de formato (comas o comillas): {e}")

    riot_id = str(cfg.get("riot_id", "")).strip()
    if "#" not in riot_id or riot_id.startswith("TuNombre"):
        fail('Edita config.json y pon tu Riot ID real, por ejemplo "Xenredda#meow".')
    cfg["name"], cfg["tag"] = riot_id.rsplit("#", 1)

    cfg["region"] = str(cfg.get("region", "")).strip().upper()
    if cfg["region"] not in REGIONS:
        fail(f"Región '{cfg['region']}' no válida. Opciones: {', '.join(REGIONS)}")

    def to_int(key, default, low, high):
        try:
            return max(low, min(high, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    cfg["recent_matches"] = to_int("recent_matches", 20, 1, 30)
    cfg["last_games"] = to_int("last_games", 5, 0, 10)
    return cfg


def riot_get(url, key, soft=False):
    """GET con errores claros y reintentos si hay límite de uso."""
    r = None
    for attempt in range(3):
        r = requests.get(url, headers={"X-Riot-Token": key}, timeout=20)
        if r.status_code == 429 and attempt < 2:
            time.sleep(int(r.headers.get("Retry-After", "5")))
            continue
        break

    if r.status_code == 200:
        return r.json()
    if soft:
        warn(f"Riot respondió {r.status_code} en una consulta; la omito.")
        return None
    if r.status_code in (401, 403):
        fail(f"Riot rechazó tu API key (error {r.status_code}). Revisa el secret RIOT_API_KEY.")
    if r.status_code == 404:
        return None
    fail(f"Riot respondió con error {r.status_code}: {r.text[:200]}")


# ---------------------------------------------------------------- datos

def fetch_games(regional, puuid, count, key):
    """Últimas partidas de TODOS los modos (sin remakes), de nueva a vieja."""
    ids = riot_get(
        f"https://{regional}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids"
        f"?start=0&count={count}",
        key,
        soft=True,
    ) or []

    games = []
    for match_id in ids:
        m = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/matches/{match_id}", key, soft=True)
        time.sleep(0.1)
        if not m:
            continue
        info = m.get("info", {})
        players = info.get("participants", [])
        me = next((p for p in players if p.get("puuid") == puuid), None)
        duration = info.get("gameDuration", 0)
        queue = info.get("queueId", 0)
        if not me or queue in SKIP_QUEUES or me.get("gameEndedInEarlySurrender") or duration < 300:
            continue
        games.append(
            {
                "me": me,
                "players": players,
                "queue": queue,
                "duration": duration,
                "team_kills": sum(p["kills"] for p in players if p["teamId"] == me["teamId"]),
                "ended": info.get("gameEndTimestamp") or info.get("gameCreation", 0),
            }
        )
    return games


def load_static():
    """Versión del juego y rutas de iconos de hechizos y runas."""
    try:
        version = requests.get(f"{DD}/api/versions.json", timeout=20).json()[0]
        base = f"{DD}/cdn/{version}/data/es_MX"
        spells = requests.get(f"{base}/summoner.json", timeout=20).json()["data"]
        styles = requests.get(f"{base}/runesReforged.json", timeout=20).json()
    except Exception as e:
        fail(f"No pude cargar los datos de Data Dragon: {e}")

    runes = {}
    for style in styles:
        runes[style["id"]] = style["icon"]
        for slot in style["slots"]:
            for rune in slot["runes"]:
                runes[rune["id"]] = rune["icon"]
    return version, {int(s["key"]): s["image"]["full"] for s in spells.values()}, runes


_cache = {}


def data_uri(url, size):
    """GitHub bloquea imágenes externas dentro de un SVG: hay que incrustarlas."""
    if (url, size) in _cache:
        return _cache[(url, size)]
    uri = None
    try:
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        raw, mime = r.content, "image/png"
        if url.endswith(".svg"):
            mime = "image/svg+xml"
        elif Image:
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
            if "/images/ranked-emblem/emblem-" in url:
                bounds = img.getchannel("A").getbbox()
                if bounds:
                    img = img.crop(bounds)
            img.thumbnail((size * 2, size * 2))
            out = io.BytesIO()
            img.save(out, "PNG", optimize=True)
            raw = out.getvalue()
        uri = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    except Exception as e:
        warn(f"No pude cargar {url}: {e}")
    _cache[(url, size)] = uri
    return uri


# ------------------------------------------------------------------ dibujo

def text(x, y, value, size=12, color=TXT, bold=False, anchor="start"):
    weight = ' font-weight="700"' if bold else ""
    return (
        f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
        f'text-anchor="{anchor}"{weight}>{escape(str(value))}</text>'
    )


def rect(x, y, w, h, color, r=6):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{color}"/>'


def image(url, x, y, size, radius=4):
    """Imagen cuadrada con esquinas redondeadas (radius = size/2 -> círculo)."""
    uri = data_uri(url, size) if url else None
    if not uri:
        return rect(x, y, size, size, "#44444f", radius)
    return (
        f'<svg x="{x}" y="{y}" width="{size}" height="{size}">'
        f'<clipPath id="c{x}_{y}"><rect width="{size}" height="{size}" rx="{radius}"/></clipPath>'
        f'<image href="{uri}" width="{size}" height="{size}" clip-path="url(#c{x}_{y})"/></svg>'
    )


def champ_url(version, champ):
    return f"{DD}/cdn/{version}/img/champion/{ICON_FIXES.get(champ, champ)}.png"


def kda_ratio(k, d, a):
    return "Perfect" if d == 0 else f"{(k + a) / d:.2f}:1"


def kda_color(k, d, a):
    ratio = 99 if d == 0 else (k + a) / d
    return "#ff8200" if ratio >= 5 else BLUE if ratio >= 4 else TEAL if ratio >= 3 else MUTED


def header(cfg, summoner, version):
    icon = f"{DD}/cdn/{version}/img/profileicon/{summoner.get('profileIconId', 0)}.png"
    name, tag = cfg["name"], cfg["tag"]
    return "".join(
        [
            rect(0, 0, 900, 124, PANEL, 8),
            image(icon, 20, 16, 84, 18),
            rect(40, 90, 44, 20, "#202027", 10),
            text(62, 104, summoner.get("summonerLevel", "?"), 11, bold=True, anchor="middle"),
            f'<text x="124" y="52" font-size="26" font-weight="700" fill="{TXT}">{escape(name)}'
            f'<tspan font-weight="400" fill="{MUTED}"> #{escape(tag)}</tspan></text>',
            rect(124, 66, 54, 22, HEAD, 4),
            text(151, 81, cfg["region"], 12, bold=True, anchor="middle"),
            text(124, 108, f"Actualizado: {datetime.now(MX_TZ):%d/%m/%Y}", 11, MUTED),
        ]
    )


def rank_panel(y, title, entry, peak, history):
    """Panel de una cola. Devuelve (svg, alto)."""
    height = 120 + (52 if peak else 0) + (30 + 22 * len(history) if history else 0)
    out = [rect(0, y, 270, height, PANEL), rect(0, y, 270, 34, HEAD), text(12, y + 22, title, 13, bold=True)]

    out.append(f'<circle cx="43" cy="{y + 76}" r="31" fill="{HEAD}"/>')
    if entry:
        tier = entry["tier"]
        division = "" if tier in APEX else " " + ROMAN_TO_NUM.get(entry["rank"], entry["rank"])
        wins, losses = entry["wins"], entry["losses"]
        wr = round(wins / max(1, wins + losses) * 100)
        out += [
            image(CREST_URL.format(tier=tier.lower()), 11, y + 44, 64, 0),
            text(84, y + 73, TIERS_ES.get(tier, tier.title()) + division, 17, bold=True),
            text(84, y + 92, f"{entry['leaguePoints']} LP", 12, MUTED),
            text(258, y + 73, f"{wins}V {losses}D", 11, MUTED, anchor="end"),
            text(258, y + 92, f"{wr}% victorias", 11, MUTED, anchor="end"),
        ]
    else:
        out.append(text(84, y + 81, "Sin clasificar", 16, MUTED, bold=True))

    cur = y + 120
    if peak:
        label, lp = peak
        tier = TIERS_EN.get(label.split()[0].lower(), "emerald")
        out += [
            f'<circle cx="43" cy="{cur + 15}" r="22" fill="{HEAD}"/>',
            image(CREST_URL.format(tier=tier), 24, cur - 4, 38, 0),
            text(84, cur + 13, label, 13, bold=True),
            text(84, cur + 30, f"{lp} LP", 11, MUTED),
            rect(184, cur + 7, 74, 18, BLUE, 9),
            text(221, cur + 20, "Mejor nivel", 10, bold=True, anchor="middle"),
        ]
        cur += 52
    if history:
        out += [
            rect(0, cur, 270, 24, HEAD, 0),
            text(12, cur + 16, "Temporada", 11, bold=True),
            text(100, cur + 16, "Tier", 11, bold=True),
            text(258, cur + 16, "LP", 11, bold=True, anchor="end"),
        ]
        for i, (season, label, lp) in enumerate(history):
            row = cur + 28 + 22 * i
            tier = TIERS_EN.get(label.split()[0].lower(), "iron")
            out += [
                text(12, row + 13, season, 10, MUTED),
                image(CREST_URL.format(tier=tier), 96, row - 2, 22, 0),
                text(120, row + 13, label, 11),
                text(258, row + 13, lp, 11, MUTED, anchor="end"),
            ]
    return "".join(out), height


def summary_panel(y, games, version):
    x = 278
    out = [rect(x, y, 622, 180, PANEL), rect(x, y, 622, 34, HEAD), text(x + 12, y + 22, "Partidas recientes", 13, bold=True)]
    if not games:
        out.append(text(x + 311, y + 110, "No hay partidas recientes", 13, MUTED, anchor="middle"))
        return "".join(out)

    n = len(games)
    wins = sum(bool(g["me"]["win"]) for g in games)
    k, d, a = (sum(g["me"][s] for g in games) for s in ("kills", "deaths", "assists"))
    team = sum(g["team_kills"] for g in games)
    wr = round(wins / n * 100)

    # Gráfica de dona: rojo = derrotas de fondo, azul = victorias encima
    cx, cy, r = x + 62, y + 110, 38
    circ = 2 * 3.14159265 * r
    out += [
        text(x + 12, y + 55, f"{n}P {wins}V {n - wins}D", 11, MUTED),
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{RED}" stroke-width="13"/>',
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{BLUE}" stroke-width="13" '
        f'stroke-dasharray="{circ * wins / n:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>',
        text(cx, cy + 5, f"{wr}%", 14, BLUE, True, "middle"),
        f'<text x="{x + 120}" y="{y + 92}" font-size="12" fill="{TXT}">{k / n:.1f} / '
        f'<tspan fill="{RED}">{d / n:.1f}</tspan> / {a / n:.1f}</text>',
        text(x + 120, y + 118, kda_ratio(k, d, a), 20, bold=True),
        text(x + 120, y + 137, f"C/Kill {round((k + a) / team * 100) if team else 0}%", 11, RED),
    ]

    champs = defaultdict(lambda: [0, 0, 0, 0, 0])  # partidas, victorias, k, d, a
    for g in games:
        me = g["me"]
        c = champs[me["championName"]]
        for i, v in enumerate((1, int(me["win"]), me["kills"], me["deaths"], me["assists"])):
            c[i] += v
    out.append(text(x + 238, y + 55, "Campeones recientes", 11, MUTED))
    top = sorted(champs.items(), key=lambda kv: (-kv[1][0], -kv[1][1]))[:3]
    for i, (champ, (played, won, ck, cd, ca)) in enumerate(top):
        row = y + 68 + 34 * i
        rate = round(won / played * 100)
        out += [
            image(champ_url(version, champ), x + 238, row, 26, 13),
            text(x + 272, row + 11, f"{rate}% ({won}V / {played - won}D)", 11, RED if rate >= 60 else MUTED),
            text(x + 272, row + 25, f"{kda_ratio(ck, cd, ca)} KDA", 11, kda_color(ck, cd, ca)),
        ]

    roles = Counter(g["me"].get("teamPosition") for g in games)
    most = max([roles[key] for key, _ in ROLES] + [1])
    out.append(text(x + 520, y + 55, "Rol preferido", 11, MUTED, anchor="middle"))
    for i, (key, label) in enumerate(ROLES):
        bx = x + 446 + 33 * i
        h = round(84 * roles[key] / most)
        out.append(rect(bx, y + 68, 16, 84, HEAD, 2))
        if h:
            out.append(rect(bx, y + 152 - h, 16, h, BLUE, 2))
        out.append(text(bx + 8, y + 168, label, 9, MUTED, anchor="middle"))
    return "".join(out)


def match_card(y, g, version, spells, runes):
    x, me, win = 278, g["me"], g["me"]["win"]
    bg, accent, dark = ("#28344e", BLUE, "#2f436e") if win else ("#59343b", RED, "#703c47")
    mins, secs = divmod(g["duration"], 60)
    when = datetime.fromtimestamp(g["ended"] / 1000, tz=MX_TZ)
    k, d, a = me["kills"], me["deaths"], me["assists"]
    cs = me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0)
    kp = round((k + a) / g["team_kills"] * 100) if g["team_kills"] else 0

    out = [
        rect(x, y, 622, 96, accent),
        rect(x + 5, y, 617, 96, bg, 4),
        text(x + 14, y + 20, QUEUE_NAMES.get(g["queue"], "Otro modo"), 12, "#8fb4ff" if win else "#ff8696", True),
        text(x + 14, y + 36, f"{when.day} {MONTHS[when.month - 1]} {when.year}", 11, MUTED),
        rect(x + 14, y + 49, 50, 1, dark, 0),
        text(x + 14, y + 68, "Victoria" if win else "Derrota", 11, bold=True),
        text(x + 14, y + 83, f"{mins} min {secs:02d} s", 11, MUTED),
        image(champ_url(version, me["championName"]), x + 118, y + 10, 50, 25),
        rect(x + 150, y + 46, 20, 16, "#202027", 8),
        text(x + 160, y + 58, me.get("champLevel", ""), 10, anchor="middle"),
    ]

    # Hechizos y runas
    for i, key in enumerate(("summoner1Id", "summoner2Id")):
        full = spells.get(me.get(key))
        url = f"{DD}/cdn/{version}/img/spell/{full}" if full else None
        out.append(image(url, x + 176, y + 13 + 23 * i, 21))
    styles = me.get("perks", {}).get("styles", [])
    if len(styles) >= 2 and styles[0].get("selections"):
        for i, rune_id in enumerate((styles[0]["selections"][0]["perk"], styles[1]["style"])):
            url = f"{DD}/cdn/img/{runes[rune_id]}" if rune_id in runes else None
            out.append(image(url, x + 200, y + 13 + 23 * i, 21, 10))

    for i in range(7):
        item = me.get(f"item{i}", 0)
        ix = x + 118 + 22 * i
        if item:
            out.append(image(f"{DD}/cdn/{version}/img/item/{item}.png", ix, y + 68, 20))
        else:
            out.append(rect(ix, y + 68, 20, 20, dark, 4))

    out += [
        f'<text x="{x + 238}" y="{y + 31}" font-size="15" font-weight="700" fill="{TXT}">{k} / '
        f'<tspan fill="{RED if win else "#ff8696"}">{d}</tspan> / {a}</text>',
        text(x + 238, y + 50, f"{kda_ratio(k, d, a)} KDA", 11, MUTED),
        text(x + 340, y + 27, f"C/Kill {kp}%", 11, "#ff8696"),
        text(x + 340, y + 43, f"CS {cs} ({cs / (g['duration'] / 60):.1f})", 11, MUTED),
    ]
    multi = MULTIKILLS.get(min(me.get("largestMultiKill", 0), 5))
    if multi:
        out += [rect(x + 280, y + 69, 100, 18, RED, 9), text(x + 330, y + 82, multi, 10, bold=True, anchor="middle")]

    # Los 10 jugadores, una columna por equipo
    for col, team_id in enumerate((100, 200)):
        team = [p for p in g["players"] if p["teamId"] == team_id][:5]
        for i, p in enumerate(team):
            px, py = x + 432 + 94 * col, y + 8 + 17 * i
            nick = p.get("riotIdGameName") or p.get("summonerName") or "?"
            nick = nick if len(nick) <= 11 else nick[:10] + "…"
            mine = p.get("puuid") == me.get("puuid")
            out += [
                image(champ_url(version, p["championName"]), px, py, 14, 3),
                text(px + 18, py + 11, nick, 10, TXT if mine else MUTED, mine),
            ]
    return "".join(out)


def build_card(cfg, summoner, entries, games, version, spells, runes):
    by_queue = {e["queueType"]: e for e in entries}
    parts = [header(cfg, summoner, version)]

    left = 132
    for key, queue_type, title in (
        ("solo", "RANKED_SOLO_5x5", "Clasificatoria solo/dúo"),
        ("flex", "RANKED_FLEX_SR", "Clasificatoria flexible"),
    ):
        svg, h = rank_panel(
            left,
            title,
            by_queue.get(queue_type),
            cfg.get("peak", {}).get(key),
            cfg.get("history", {}).get(key, []),
        )
        parts.append(svg)
        left += h + 8

    parts.append(summary_panel(132, games, version))
    right = 132 + 188
    for g in games[: cfg["last_games"]]:
        parts.append(match_card(right, g, version, spells, runes))
        right += 104

    height = max(left, right) - 8
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="900" height="{height}" '
        f'viewBox="0 0 900 {height}" font-family="Segoe UI, Roboto, Helvetica, Arial, sans-serif">'
        + rect(0, 0, 900, height, BG, 8)
        + "".join(parts)
        + "</svg>"
    )


def update_readme():
    try:
        with open("README.md", encoding="utf-8") as f:
            readme = f.read()
    except FileNotFoundError:
        fail("No encuentro README.md.")

    pattern = re.compile(r"<!--LOL_START-->.*?<!--LOL_END-->", re.S)
    if not pattern.search(readme):
        fail("Tu README.md no tiene los marcadores <!--LOL_START--> y <!--LOL_END-->.")

    block = (
        "<!--LOL_START-->\n"
        f'<p align="center"><img src="./{CARD_FILE}" width="900" alt="Mi perfil de League of Legends"></p>\n'
        "<!--LOL_END-->"
    )
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(pattern.sub(lambda _: block, readme))


def main():
    key = os.environ.get("RIOT_API_KEY", "").strip()
    if not key:
        fail("Falta el secret RIOT_API_KEY (Settings > Secrets and variables > Actions).")

    cfg = load_config()
    platform, acc_route, match_route = REGIONS[cfg["region"]]

    acc = riot_get(
        f"https://{acc_route}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/"
        f"{requests.utils.quote(cfg['name'])}/{requests.utils.quote(cfg['tag'])}",
        key,
    )
    if acc is None:
        fail(f"No encontré la cuenta {cfg['name']}#{cfg['tag']}.")
    puuid = acc["puuid"]

    summoner = riot_get(
        f"https://{platform}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}", key, soft=True
    ) or {}
    entries = riot_get(
        f"https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}", key
    ) or []
    games = fetch_games(match_route, puuid, cfg["recent_matches"], key)
    version, spells, runes = load_static()

    with open(CARD_FILE, "w", encoding="utf-8") as f:
        f.write(build_card(cfg, summoner, entries, games, version, spells, runes))
    update_readme()
    print(f"Listo: {CARD_FILE} generado con {len(games)} partidas.")


if __name__ == "__main__":
    main()
