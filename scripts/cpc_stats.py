"""Pone tus stats de CPC Judge (API v2 de DMOJ) en el README, entre los marcadores."""
import json
import os
import time
import urllib.parse
import urllib.request
from collections import Counter

START = "<!-- CPC:START -->"
END = "<!-- CPC:END -->"
MAX_PAGINAS = 30   # tope de páginas por lista
MAX_ENVIOS = 10    # envíos recientes que se muestran


def pedir(url):
    headers = {"Accept": "application/json", "User-Agent": "readme-stats"}
    token = os.environ.get("CPC_API_KEY", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    time.sleep(1)  # la API limita las peticiones por minuto
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        respuesta = json.load(r)
    if "error" in respuesta:
        raise RuntimeError(respuesta["error"])
    return respuesta["data"]


def lista(url):
    """Junta las páginas de un endpoint de lista. Devuelve (objetos, completa)."""
    objetos, pagina = [], 1
    sep = "&" if "?" in url else "?"
    while True:
        data = pedir(f"{url}{sep}page={pagina}")
        objetos += data["objects"]
        if pagina >= data["total_pages"]:
            return objetos, True
        if pagina >= MAX_PAGINAS:
            return objetos, False
        pagina += 1


def opcional(url):
    """Como lista(), pero si el endpoint falla solo se omite esa sección."""
    try:
        return lista(url)
    except Exception as e:
        print(f"Aviso: no se pudo leer {url.split('/api/v2/')[-1]}: {e}")
        return [], False


def v(valor):
    if valor is None or valor == "":
        return "-"
    if isinstance(valor, float):
        valor = f"{valor:.3f}".rstrip("0").rstrip(".")
    return str(valor).replace("<", "&lt;").replace("|", "\\|")


def tabla(encabezados, filas):
    out = ["| " + " | ".join(encabezados) + " |", "|" + "---|" * len(encabezados)]
    out += ["| " + " | ".join(v(c) for c in fila) + " |" for fila in filas]
    return "\n".join(out)


def plegable(titulo, contenido):
    return f"<details>\n<summary>{titulo}</summary>\n\n{contenido}\n\n</details>"


def generar(url_usuario):
    base, usuario = url_usuario.rstrip("/").rsplit("/user/", 1)
    u = pedir(url_usuario)["object"]
    filtro = urllib.parse.urlencode({"user": u["username"]})

    envios, envios_completos = opcional(f"{base}/submissions?{filtro}")
    participaciones, _ = opcional(f"{base}/participations?{filtro}")
    problemas = {p["code"]: p for p in opcional(f"{base}/problems")[0]}
    concursos = {c["key"]: c for c in opcional(f"{base}/contests")[0]}
    ids_org = u.get("organizations") or []
    orgs = []
    if ids_org:
        q = urllib.parse.urlencode([("id", i) for i in ids_org])
        orgs = opcional(f"{base}/organizations?{q}")[0]

    resueltos = u.get("solved_problems") or []
    mis_concursos = u.get("contests") or []

    bloques = [f"### CPC Judge · {v(u['username'])}"]
    bloques.append(tabla(
        ["Puntos", "Performance points", "Resueltos", "Rating", "Rango", "Concursos", "ID"],
        [[u.get("points"), u.get("performance_points"), u.get("problem_count"),
          u.get("rating"), u.get("rank"), len(mis_concursos), u.get("id")]],
    ))
    if orgs:
        bloques.append("**Organizaciones:** " + ", ".join(v(o.get("short_name")) for o in orgs))

    if envios:
        total = len(envios)
        veredictos = Counter(e.get("result") or "En proceso" for e in envios)
        lenguajes = Counter(e.get("language") or "-" for e in envios)
        aviso = "" if envios_completos else " (lista parcial)"
        bloques.append(f"#### Envíos: {total}{aviso} · Aceptados: {veredictos['AC'] / total:.0%}")
        bloques.append(tabla(
            ["Veredicto", "Envíos", "%"],
            [[k, n, f"{n / total:.1%}"] for k, n in veredictos.most_common()],
        ))
        bloques.append(tabla(["Lenguaje", "Envíos"], lenguajes.most_common()))
        recientes = sorted(envios, key=lambda e: e.get("date") or "", reverse=True)[:MAX_ENVIOS]
        bloques.append("#### Últimos envíos")
        bloques.append(tabla(
            ["Fecha", "Problema", "Lenguaje", "Resultado", "Puntos", "Tiempo (s)", "Memoria (KB)"],
            [[(e.get("date") or "")[:10], e.get("problem"), e.get("language"), e.get("result"),
              e.get("points"), e.get("time"), e.get("memory")] for e in recientes],
        ))

    if mis_concursos:
        bloques.append("#### Concursos")
        bloques.append(tabla(
            ["Concurso", "Puntaje", "Tiempo acumulado", "Rating", "Rating bruto", "Performance"],
            [[concursos.get(c["key"], {}).get("name", c["key"]), c.get("score"),
              c.get("cumulative_time"), c.get("rating"), c.get("raw_rating"),
              c.get("performance")] for c in mis_concursos],
        ))

    virtuales = [p for p in participaciones if (p.get("virtual_participation_number") or 0) > 0]
    if participaciones:
        bloques.append(f"**Participaciones:** {len(participaciones)} (virtuales: {len(virtuales)})")

    categorias = Counter(t for c in resueltos for t in problemas.get(c, {}).get("types", []))
    if categorias:
        bloques.append("#### Resueltos por categoría")
        bloques.append(tabla(["Categoría", "Problemas"], categorias.most_common()))

    if resueltos:
        filas = []
        for codigo in resueltos:
            p = problemas.get(codigo, {})
            filas.append([codigo, p.get("name"), p.get("group"), p.get("points")])
        bloques.append(plegable(
            f"Problemas resueltos ({len(resueltos)})",
            tabla(["Código", "Nombre", "Grupo", "Puntos"], filas),
        ))

    return "\n\n".join(bloques)


def main():
    bloque = generar(os.environ["CPC_API_URL"].strip())
    with open("README.md", encoding="utf-8") as f:
        readme = f.read()
    antes, inicio, resto = readme.partition(START)
    _, fin, despues = resto.partition(END)
    if not inicio or not fin:
        raise SystemExit(f"Faltan los marcadores {START} y {END} en README.md")
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(f"{antes}{START}\n{bloque}\n{END}{despues}")


if __name__ == "__main__":
    main()