"""
Captura las alturas observadas por los mareógrafos del SHN.

v3 (2026-12-11): desde el 1/12/2026 la página de hidro.gob.ar carga los
datos por JavaScript desde una API nueva:
    https://api.shn.gob.ar/altura-mareas/                 -> JSON (serie completa)
    https://api.shn.gob.ar/altura-mareas/alturas_medidas  -> CSV descargable
Estructura del JSON (deducida del JS de la página):
    {"fechaHora": ...,
     "data": [ {"intervalo": "<ISO>",
                "valores": [ {"estacion": {"id","nombre","codigo"},
                              "altura": float, "prediccion": float,
                              "fechaHora": "<ISO lectura>"}, ... ]}, ... ]}

Orden de intento: CSV (parser viejo, mismo formato que antes) -> JSON.
Siempre se guarda la respuesta cruda en data/alturas_raw/ para poder
reprocesar si el parseo falla.

La salida NO cambia: data/historico_alturas.jsonl con
    {"estacion", "fecha_hora": "dd/mm/aaaa HH:MM" (hora ART), "altura_m": "0.91"}
así modelo_marea_estuario la sigue leyendo igual. Del JSON se agregan
además "prediccion_m" y "lectura" (campos extra, no molestan).
"""
import csv
import io
import json
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

API = "https://api.shn.gob.ar/altura-mareas"
URL_JSON = API + "/"
URL_CSV = API + "/alturas_medidas"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
DATA_DIR = Path(__file__).parent / "data"
RAW_DIR = DATA_DIR / "alturas_raw"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "*/*",
           "Referer": "https://www.hidro.gob.ar/oceanografia/AlturasMareas.asp"}

# Nombres históricos (los que ya están en historico_alturas.jsonl).
CANONICOS = {
    "martin garcia": "Martín García", "san fernando": "San Fernando",
    "buenos aires": "Buenos Aires", "palermo": "Buenos Aires",
    "norden": "Pilote Norden", "la plata": "La Plata", "atalaya": "Atalaya",
    "oyarvide": "Oyarvide", "san clemente": "San Clemente",
    "mar del plata": "Mar del Plata", "belgrano": "Puerto Belgrano",
    "ushuaia": "Ushuaia",
}


def _sin_acentos(s: str) -> str:
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower()


def canonico(nombre: str) -> str:
    n = _sin_acentos(nombre or "")
    for clave, valor in CANONICOS.items():
        if clave in n:
            return valor
    return (nombre or "").strip()


def a_art(texto) -> str | None:
    """ISO (con o sin zona) o 'dd/mm/aaaa HH:MM' -> 'dd/mm/aaaa HH:MM' en ART."""
    if not texto:
        return None
    s = str(texto).strip()
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            pass
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is not None:  # con zona -> a hora argentina; sin zona -> ya es ART
        t = t.astimezone(ART)
    return t.strftime("%d/%m/%Y %H:%M")


def num(v) -> str | None:
    try:
        x = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if x != x or not -5 < x < 10:  # NaN o fuera de rango físico
        return None
    return f"{x:.2f}"


def parsear_csv(texto: str) -> list[dict]:
    """Formato viejo: una fila por fecha-hora, una columna por mareógrafo.
    Se detecta el separador (';' o ',')."""
    primera = texto.lstrip("﻿").splitlines()[0] if texto.strip() else ""
    sep = ";" if primera.count(";") >= primera.count(",") else ","
    filas = [f for f in csv.reader(io.StringIO(texto.lstrip("﻿")), delimiter=sep)
             if any(c.strip() for c in f)]
    if len(filas) < 2 or len(filas[0]) < 2:
        return []
    estaciones = [canonico(e) for e in filas[0][1:]]
    regs = []
    for fila in filas[1:]:
        fh = a_art(fila[0]) if fila else None
        if not fh:
            continue
        for est, val in zip(estaciones, fila[1:]):
            alt = num(val)
            if alt is not None and est:
                regs.append({"estacion": est, "fecha_hora": fh, "altura_m": alt})
    return regs


def parsear_json(obj) -> list[dict]:
    data = obj.get("data") if isinstance(obj, dict) else obj
    regs = []
    for fila in data or []:
        intervalo = fila.get("intervalo") or fila.get("fechaHora") or fila.get("fecha_hora")
        for v in fila.get("valores") or []:
            est = v.get("estacion")
            nombre = est.get("nombre") if isinstance(est, dict) else est
            alt = num(v.get("altura"))
            fh = a_art(intervalo or v.get("fechaHora"))
            if alt is None or not fh or not nombre:
                continue
            r = {"estacion": canonico(nombre), "fecha_hora": fh, "altura_m": alt}
            pred = num(v.get("prediccion"))
            if pred is not None:
                r["prediccion_m"] = pred
            if v.get("fechaHora"):
                r["lectura"] = a_art(v["fechaHora"])
            regs.append(r)
    return regs


def bajar(url: str, ts: str, sufijo: str) -> str | None:
    try:
        r = requests.get(url, timeout=60, headers=HEADERS)
        print(f"{url} -> HTTP {r.status_code}, {len(r.content)} bytes, {r.headers.get('content-type')}")
        (RAW_DIR / f"alturas_{ts}_{sufijo}").write_bytes(r.content)
        if r.ok:
            return r.content.decode(r.encoding or "utf-8", errors="replace")
    except requests.RequestException as e:
        print(f"{url} -> ERROR {e}")
    return None


def main():
    DATA_DIR.mkdir(exist_ok=True)
    RAW_DIR.mkdir(exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    fuente, regs = None, []
    texto = bajar(URL_CSV, ts, "api.csv")
    if texto:
        regs = parsear_csv(texto)
        fuente = "api_csv"
    if not regs:
        texto = bajar(URL_JSON, ts, "api.json")
        if texto:
            try:
                regs = parsear_json(json.loads(texto))
                fuente = "api_json"
            except json.JSONDecodeError as e:
                print(f"JSON inválido: {e}")

    # Si el CSV salió bien igual guardamos el JSON (trae la predicción).
    elif not (RAW_DIR / f"alturas_{ts}_api.json").exists():
        bajar(URL_JSON, ts, "api.json")

    # dedupe (estacion, fecha_hora)
    vistos, unicos = set(), []
    for r in regs:
        k = (r["estacion"], r["fecha_hora"])
        if k not in vistos:
            vistos.add(k)
            unicos.append(r)

    snapshot = {"capturado_en": datetime.now(timezone.utc).isoformat(),
                "fuente": fuente, "cantidad_registros": len(unicos), "mediciones": unicos}
    (DATA_DIR / f"alturas_{ts}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    with (DATA_DIR / "historico_alturas.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(snapshot, ensure_ascii=False) + "\n")

    por_est = {}
    for r in unicos:
        por_est.setdefault(r["estacion"], []).append(r["fecha_hora"])
    print(f"Fuente: {fuente} — {len(unicos)} mediciones")
    for e, fs in sorted(por_est.items()):
        print(f"  {e:16s} {len(fs):5d}  {min(fs, key=lambda s: datetime.strptime(s, '%d/%m/%Y %H:%M'))}"
              f" -> {max(fs, key=lambda s: datetime.strptime(s, '%d/%m/%Y %H:%M'))}")
    if not unicos:
        print("SIN DATOS: revisar los crudos en data/alturas_raw/")
        sys.exit(1)  # que el workflow quede en rojo y se note


if __name__ == "__main__":
    main()
