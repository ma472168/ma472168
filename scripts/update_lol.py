import json
import os
import re
import sys
import time

import requests

# region -> (servidor de la liga, ruta regional para buscar la cuenta)
REGIONS = {
    "LAN": ("la1", "americas"),
    "LAS": ("la2", "americas"),
    "NA": ("na1", "americas"),
    "BR": ("br1", "americas"),
    "OCE": ("oc1", "americas"),
    "EUW": ("euw1", "europe"),
    "EUNE": ("eun1", "europe"),
    "TR": ("tr1", "europe"),
    "RU": ("ru", "europe"),
    "KR": ("kr", "asia"),
    "JP": ("jp1", "asia"),
}

QUEUES = {"solo": "RANKED_SOLO_5x5", "flex": "RANKED_FLEX_SR"}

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

ICON_URL = (
    "https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-static-assets/"
    "global/default/images/ranked-mini-regalia/{tier}.png"
)


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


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

    return name, tag, region, queue


def riot_get(url, key):
    """GET con mensajes de error claros y un reintento si hay límite de uso."""
    for attempt in range(2):
        r = requests.get(url, headers={"X-Riot-Token": key}, timeout=20)
        if r.status_code == 429 and attempt == 0:
            time.sleep(int(r.headers.get("Retry-After", "5")))
            continue
        break

    if r.status_code in (401, 403):
        fail(
            "Riot rechazó tu API key (error %d). Revisa que el secret se llame "
            "RIOT_API_KEY, que esté bien copiado y que tu producto esté aprobado."
            % r.status_code
        )
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        fail(f"Riot respondió con error {r.status_code}: {r.text[:200]}")
    return r.json()


def build_block(name, tag, region, queue_label, entry):
    if entry is None:
        return (
            "<!--LOL_START-->\n"
            f"**Sin clasificar** en {queue_label}  \n"
            f"<sub>{name}#{tag} · {region}</sub>\n"
            "<!--LOL_END-->"
        )

    tier = entry["tier"]
    tier_es = TIERS_ES.get(tier, tier.capitalize())
    division = "" if tier in APEX else " " + ROMAN_TO_NUM.get(entry["rank"], entry["rank"])
    lp = entry["leaguePoints"]
    wins, losses = entry["wins"], entry["losses"]
    total = wins + losses
    wr = round(wins / total * 100) if total else 0
    icon = ICON_URL.format(tier=tier.lower())

    return (
        "<!--LOL_START-->\n"
        "<table><tr>\n"
        f'<td><img src="{icon}" width="90" alt="{tier_es}"></td>\n'
        "<td>\n"
        f"<b>{tier_es}{division}</b> · {lp} LP<br>\n"
        f"{wins}V {losses}D · {wr}% victorias<br>\n"
        f"<sub>{name}#{tag} · {region} · {queue_label}</sub>\n"
        "</td>\n"
        "</tr></table>\n"
        "<!--LOL_END-->"
    )


def main():
    key = os.environ.get("RIOT_API_KEY", "").strip()
    if not key:
        fail("Falta el secret RIOT_API_KEY (Settings > Secrets and variables > Actions).")

    name, tag, region, queue = load_config()
    platform, regional = REGIONS[region]

    acc = riot_get(
        f"https://{regional}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/"
        f"{requests.utils.quote(name)}/{requests.utils.quote(tag)}",
        key,
    )
    if acc is None:
        fail(f"No encontré la cuenta {name}#{tag}. Revisa mayúsculas, espacios y el tag.")

    entries = riot_get(
        f"https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{acc['puuid']}",
        key,
    )
    entries = entries or []
    entry = next((e for e in entries if e["queueType"] == QUEUES[queue]), None)

    queue_label = "Solo/Dúo" if queue == "solo" else "Flex"
    block = build_block(name, tag, region, queue_label, entry)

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

    new_readme = pattern.sub(lambda _: block, readme)
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(new_readme)

    print("Listo:", "sin clasificar" if entry is None else f"{entry['tier']} {entry['rank']} {entry['leaguePoints']} LP")


if __name__ == "__main__":
    main()
