"""
Consulta tu rango y tus últimas partidas de League of Legends en la API
de Riot y lo escribe en tu README.md entre los marcadores:

    <!--LOL_START-->
    <!--LOL_END-->

Lee tu configuración de config.json y la API key de la variable
de entorno RIOT_API_KEY (el "secret" de GitHub).
"""
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

import requests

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

QUEUES = {"solo": "RANKED_SOLO_5x5", "flex": "RANKED_FLEX_SR"}
QUEUE_IDS = {"solo": 420, "flex": 440}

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

ROMAN_TO_NUM = {"I": "1", "II": "2", "III": "3", "IV": "4"}
APEX = {"MASTER", "GRANDMASTER", "CHALLENGER"}  # no tienen división

RANK_ICON_URL = (
    "https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-static-assets/"
    "global/default/images/ranked-mini-crests/{tier}.svg"
)

# Nombres internos de Riot que no coinciden con el nombre del icono
ICON_FIXES = {"FiddleSticks": "Fiddlesticks"}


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
    name, tag = riot_id.rsplit("#", 1)

    region = str(cfg.get("region", "")).strip().upper()
    if region not in REGIONS:
        fail(f"Región '{region}' no válida. Opciones: {', '.join(REGIONS)}")

    queue = str(cfg.get("queue", "solo")).strip().lower()
    if queue not in QUEUES:
        fail("En config.json, 'queue' debe ser \"solo\" o \"flex\".")

    def to_int(key, default, low, high):
        try:
            return max(low, min(high, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    # Cuántas partidas analizar (0 = no mostrar estadísticas) y cuántas listar
    matches = to_int("recent_matches", 20, 0, 30)
    last_games = to_int("last_games", 3, 0, 10)

    return name, tag, region, queue, matches, last_games


def riot_get(url, key, soft=False):
    """GET con mensajes de error claros y un reintento si hay límite de uso.

    soft=True: si falla, avisa y devuelve None en vez de detener todo
    (se usa para las partidas, así tu rango se actualiza igual).
    """
    r = None
    for attempt in range(2):
        r = requests.get(url, headers={"X-Riot-Token": key}, timeout=20)
        if r.status_code == 429 and attempt == 0:
            time.sleep(int(r.headers.get("Retry-After", "5")))
            continue
        break

    if r.status_code == 200:
        return r.json()
    if soft:
        warn(f"Riot respondió {r.status_code} en una consulta de partidas; la omito.")
        return None
    if r.status_code in (401, 403):
        fail(
            "Riot rechazó tu API key (error %d). Revisa que el secret se llame "
            "RIOT_API_KEY, que esté bien copiado y que tu producto esté aprobado."
            % r.status_code
        )
    if r.status_code == 404:
        return None
    fail(f"Riot respondió con error {r.status_code}: {r.text[:200]}")


# ---------------------------------------------------------------- partidas

def fetch_games(regional, puuid, queue, count, key):
    """Devuelve las últimas partidas (sin remakes), de más nueva a más vieja."""
    ids = riot_get(
        f"https://{regional}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids"
        f"?queue={QUEUE_IDS[queue]}&start=0&count={count}",
        key,
        soft=True,
    ) or []

    games = []
    for match_id in ids:
        m = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/matches/{match_id}", key, soft=True)
        time.sleep(0.1)  # para no pasarnos del límite de peticiones
        if not m:
            continue
        info = m.get("info", {})
        me = next((p for p in info.get("participants", []) if p.get("puuid") == puuid), None)
        if not me:
            continue
        duration = info.get("gameDuration", 0)
        if me.get("gameEndedInEarlySurrender") or duration < 300:
            continue  # remake: no cuenta

        team_kills = sum(
            p["kills"] for p in info["participants"] if p["teamId"] == me["teamId"]
        )
        games.append(
            {
                "champ": me["championName"],
                "win": bool(me["win"]),
                "k": me["kills"],
                "d": me["deaths"],
                "a": me["assists"],
                "team_kills": team_kills,
                "duration": duration,
                "ended": info.get("gameEndTimestamp") or info.get("gameCreation", 0),
            }
        )
    return games


def kda_ratio(k, d, a):
    return "Perfect" if d == 0 else f"{(k + a) / d:.2f}:1"


def summarize(games):
    n = len(games)
    wins = sum(g["win"] for g in games)
    k = sum(g["k"] for g in games)
    d = sum(g["d"] for g in games)
    a = sum(g["a"] for g in games)
    team_k = sum(g["team_kills"] for g in games)

    per_champ = defaultdict(lambda: {"games": 0, "wins": 0, "k": 0, "d": 0, "a": 0})
    for g in games:
        c = per_champ[g["champ"]]
        c["games"] += 1
        c["wins"] += g["win"]
        c["k"] += g["k"]
        c["d"] += g["d"]
        c["a"] += g["a"]

    top = sorted(
        per_champ.items(),
        key=lambda kv: (-kv[1]["games"], -kv[1]["wins"] / kv[1]["games"]),
    )[:3]

    return {
        "n": n,
        "wins": wins,
        "losses": n - wins,
        "winrate": round(wins / n * 100),
        "avg": (k / n, d / n, a / n),
        "ratio": kda_ratio(k, d, a),
        "kp": round((k + a) / team_k * 100) if team_k else 0,
        "top": top,
    }


def ddragon_info():
    """Versión actual del juego y nombres bonitos de campeones (para los iconos)."""
    try:
        version = requests.get(
            "https://ddragon.leagueoflegends.com/api/versions.json", timeout=20
        ).json()[0]
        data = requests.get(
            f"https://ddragon.leagueoflegends.com/cdn/{version}/data/es_MX/champion.json",
            timeout=20,
        ).json()["data"]
        names = {cid: c["name"] for cid, c in data.items()}
        return version, names
    except Exception as e:  # sin iconos no pasa nada, seguimos
        warn(f"No pude cargar los iconos de campeones: {e}")
        return None, {}


def champ_icon(version, champ, size=32):
    if not version:
        return ""
    cid = ICON_FIXES.get(champ, champ)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{cid}.png"
    return f'<img src="{url}" width="{size}" alt="{champ}">'


def pretty_name(names, champ):
    cid = ICON_FIXES.get(champ, champ)
    return names.get(cid) or re.sub(r"(?<!^)(?=[A-Z])", " ", champ)


# ------------------------------------------------------------------ bloques

def rank_html(name, tag, region, queue_label, entry):
    if entry is None:
        return (
            f"**Sin clasificar** en {queue_label}  \n"
            f"<sub>{name}#{tag} · {region}</sub>"
        )

    tier = entry["tier"]
    tier_es = TIERS_ES.get(tier, tier.capitalize())
    division = "" if tier in APEX else " " + ROMAN_TO_NUM.get(entry["rank"], entry["rank"])
    lp = entry["leaguePoints"]
    wins, losses = entry["wins"], entry["losses"]
    total = wins + losses
    wr = round(wins / total * 100) if total else 0
    icon = RANK_ICON_URL.format(tier=tier.lower())

    return (
        "<table><tr>\n"
        f'<td><img src="{icon}" width="90" alt="{tier_es}"></td>\n'
        "<td>\n"
        f"<b>{tier_es}{division}</b> · {lp} LP<br>\n"
        f"{wins}V {losses}D · {wr}% victorias<br>\n"
        f"<sub>{name}#{tag} · {region} · {queue_label}</sub>\n"
        "</td>\n"
        "</tr></table>"
    )


def stats_html(s, version, names):
    k, d, a = s["avg"]
    parts = [
        f"<b>Últimas {s['n']} partidas</b> · {s['wins']}V {s['losses']}D ({s['winrate']}%) · "
        f"{k:.1f} / {d:.1f} / {a:.1f} · <b>{s['ratio']} KDA</b> · {s['kp']}% participación en kills"
    ]

    rows = []
    for champ, c in s["top"]:
        wr = round(c["wins"] / c["games"] * 100)
        rows.append(
            "<tr>"
            f"<td>{champ_icon(version, champ)}</td>"
            f"<td>{pretty_name(names, champ)}</td>"
            f"<td>{wr}% ({c['wins']}V / {c['games'] - c['wins']}D)</td>"
            f"<td>{kda_ratio(c['k'], c['d'], c['a'])} KDA</td>"
            "</tr>"
        )
    parts.append(
        "<table>\n<tr><th colspan=\"2\" align=\"left\">Campeones recientes</th>"
        "<th>Victorias</th><th>KDA</th></tr>\n" + "\n".join(rows) + "\n</table>"
    )
    return "\n\n".join(parts)


def last_games_html(games, version, names):
    rows = []
    for g in games:
        mins, secs = divmod(g["duration"], 60)
        day = datetime.fromtimestamp(g["ended"] / 1000, tz=timezone.utc).strftime("%d/%m/%Y")
        result = "🟢 Victoria" if g["win"] else "🔴 Derrota"
        rows.append(
            "<tr>"
            f"<td>{champ_icon(version, g['champ'])}</td>"
            f"<td>{pretty_name(names, g['champ'])}</td>"
            f"<td>{result}</td>"
            f"<td>{g['k']} / {g['d']} / {g['a']}</td>"
            f"<td>{mins}:{secs:02d}</td>"
            f"<td>{day}</td>"
            "</tr>"
        )
    return (
        "<table>\n<tr><th colspan=\"2\" align=\"left\">Últimas partidas</th>"
        "<th>Resultado</th><th>K / D / A</th><th>Duración</th><th>Fecha (UTC)</th></tr>\n"
        + "\n".join(rows)
        + "\n</table>"
    )


def main():
    key = os.environ.get("RIOT_API_KEY", "").strip()
    if not key:
        fail("Falta el secret RIOT_API_KEY (Settings > Secrets and variables > Actions).")

    name, tag, region, queue, n_matches, n_last = load_config()
    platform, acc_route, match_route = REGIONS[region]

    acc = riot_get(
        f"https://{acc_route}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/"
        f"{requests.utils.quote(name)}/{requests.utils.quote(tag)}",
        key,
    )
    if acc is None:
        fail(f"No encontré la cuenta {name}#{tag}. Revisa mayúsculas, espacios y el tag.")
    puuid = acc["puuid"]

    entries = riot_get(
        f"https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}", key
    ) or []
    entry = next((e for e in entries if e["queueType"] == QUEUES[queue]), None)

    queue_label = "Solo/Dúo" if queue == "solo" else "Flex"
    sections = [rank_html(name, tag, region, queue_label, entry)]

    games = []
    if n_matches > 0:
        games = fetch_games(match_route, puuid, queue, n_matches, key)
    if games:
        version, names = ddragon_info()
        sections.append(stats_html(summarize(games), version, names))
        if n_last > 0:
            sections.append(last_games_html(games[:n_last], version, names))

    block = "<!--LOL_START-->\n" + "\n\n".join(sections) + "\n<!--LOL_END-->"

    try:
        with open("README.md", encoding="utf-8") as f:
            readme = f.read()
    except FileNotFoundError:
        fail("No encuentro README.md.")

    pattern = re.compile(r"<!--LOL_START-->.*?<!--LOL_END-->", re.S)
    if not pattern.search(readme):
        fail(
            "Tu README.md no tiene los marcadores <!--LOL_START--> y <!--LOL_END-->. "
            "Pégalos donde quieras que aparezca tu rango."
        )

    with open("README.md", "w", encoding="utf-8") as f:
        f.write(pattern.sub(lambda _: block, readme))

    print("Listo:", "sin clasificar" if entry is None else f"{entry['tier']} {entry['rank']} {entry['leaguePoints']} LP", f"| {len(games)} partidas analizadas")


if __name__ == "__main__":
    main()
