#!/usr/bin/env python3
"""Ranking diario de dividendos — Bolsa de Santiago (proyecto "Acciones" de Franco).

Uso:
  python3 pipeline.py --page bolsa_actual.html --ipsa ipsa_actual.html --delta delta.json --out salida/
  python3 pipeline.py --page bolsa_actual.html --ipsa ipsa_actual.html --full base.json   --out salida/

  --page   HTML publicado hoy del artifact "Ranking Bolsa de Santiago" (fuente de la serie de precios mensuales).
  --ipsa   HTML publicado del artifact "Ranking IPSA" (solo se le reemplazan los datos).
  --delta  datos del día descargados con delta.js  {fecha, data:{tk:[mPrev,cPrev,mk,precio,dy5,ttm,payout,fd6,lq2]}}
  --full   datos completos descargados con fetch.js (formato compacto {fecha,yrs,data:{tk:[m0,c60,dy5,ttm,p,fd6,lq2,cur]}})

Salida en --out: ranking-bolsa.html, ranking-ipsa.html, informe.md, resumen.json
"""
import json, math, re, sys, argparse, os, datetime

N = 60
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
MESES_L = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
FINS = {"ILC", "QUINENCO", "CONSOGRAL"}
# Desde qué mes cuenta la historia de precios (mes = año*12 + mes-1): LATAM tras su reestructuración y acciones que empezaron a transarse hace menos de 5 años.
INICIO = {"LTM": 2022 * 12 + 10, "NUAM": 2024 * 12 + 0, "AAISA": 2022 * 12 + 6, "CGET": 2022 * 12 + 9}
SECTOR_FIX = {"ENTEL": "Comunicación y tecnología", "ENAEX": "Industrial", "EDELPA": "Industrial", "FROWARD": "Industrial",
              "EISA": "Construcción e inmobiliaria", "MOLLER": "Construcción e inmobiliaria", "CENCOMALLS": "Construcción e inmobiliaria",
              "GASCO": "Utilities", "ILC": "Financiero", "HABITAT": "Financiero", "PROVIDA": "Financiero", "CUPRUM": "Financiero",
              "QUINENCO": "Holdings", "ANTARCHILE": "Holdings", "ALMENDRAL": "Holdings", "INDISA": "Salud", "LAS CONDES": "Salud",
              "NUAM": "Financiero", "AAISA": "Financiero", "PLANVITAL": "Financiero", "AFPCAPITAL": "Financiero", "CONSOGRAL": "Financiero",
              "PASUR": "Holdings", "GASCOINV": "Holdings", "ESPANOLA": "Holdings", "NAVARINO": "Holdings", "QUILICURA": "Holdings", "TRICAHUE": "Holdings",
              "POTASIOS-B": "Holdings", "NTGCLGAS": "Utilities", "OXIQUIM": "Industrial", "UNESPA": "Construcción e inmobiliaria"}


# ---------------------------------------------------------------- utilidades
def lin(x, y):
    n = len(x)
    if n < 2: return 0.0, (y[0] if y else 0.0), 0.0
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x); syy = sum((b - my) ** 2 for b in y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    m = sxy / sxx if sxx else 0.0
    b = my - m * mx
    r = sxy / math.sqrt(sxx * syy) if sxx and syy else 0.0
    return m, b, r


def clamp(v, lo, hi): return max(0.0, min(1.0, (v - lo) / (hi - lo)))
def nf(v, d): return f"{v:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def extract_js(html, name):
    i = html.index(f"const {name} = "); j = html.index("\n", i)
    return json.loads(html[i + len(f"const {name} = "):j].rstrip().rstrip(";"))


def replace_js(html, name, obj):
    i = html.index(f"const {name} = "); j = html.index("\n", i)
    return html[:i] + f"const {name} = " + json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + ";" + html[j:]


def page_m0(html):
    m = re.search(r"const label = i => \{ const t = (\d+) \+ i; return MES\[t % 12\] \+ \" \" \+ \((\d{4}) \+", html)
    return int(m.group(2)) * 12 + int(m.group(1))


# ---------------------------------------------------------------- datos base
def base_from_page(html):
    """Reconstruye la base (serie mensual, LIQ, DEBT, universo) desde la página publicada."""
    rows = extract_js(html, "ROWS"); liq = extract_js(html, "LIQ"); debt = extract_js(html, "DEBT")
    m0 = page_m0(html)
    base = {}
    for r in rows:
        base[r["tk"]] = {"sec": r["sec"], "name": r["name"], "ipsa": r["ipsa"], "m0": m0, "c": list(r["v"]), "dy": list(r["d"]),
                         "t": r["t"], "p": r["po"], "fd": debt.get(r["tk"]), "lq": liq.get(r["tk"], [0, 0])}
    return base


def apply_delta(base, delta):
    """Actualiza la serie mensual con el precio del día y reemplaza dividendos, payout, deuda y liquidez."""
    sin = []
    for tk, b in base.items():
        d = delta["data"].get(tk)
        if not d or d[3] is None: sin.append(tk); continue
        mprev, cprev, mk, px, dy, t, p, fd, lq = d[:9]
        last = b["m0"] + N - 1
        c = b["c"]
        if mk > last:  # cambió el mes: fija el cierre del mes anterior y agrega meses nuevos
            if mprev == last and cprev is not None: c[-1] = cprev
            for _ in range(mk - last): c.append(c[-1])
            c = c[-N:]; b["m0"] = mk - N + 1
        c[-1] = px; b["c"] = c
        if dy is not None: b["dy"] = dy
        if t is not None: b["t"] = t
        if p != "keep": b["p"] = p
        if fd is not None: b["fd"] = fd
        if lq is not None: b["lq"] = lq
    return sin


def agregar_nuevas(base, delta, universo):
    """Acciones del universo que aún no están en la página: se arma su serie mensual completa con los datos del día."""
    m0 = next(iter(base.values()))["m0"]; nuevas = []
    for tk, sec, name, ipsa in universo:
        if tk in base: continue
        d = delta["data"].get(tk)
        if not d or d[3] is None or len(d) < 10 or not d[9]: continue
        by = {int(k): v for k, v in d[9].items() if v is not None}
        by[d[2]] = d[3]
        c, ult = [], None
        for m in range(m0, m0 + N):
            if by.get(m) is not None: ult = by[m]
            c.append(ult)
        pri = next((x for x in c if x is not None), None)
        if pri is None: continue
        c = [pri if x is None else x for x in c]
        base[tk] = {"sec": sec, "name": name, "ipsa": bool(ipsa), "m0": m0, "c": c, "dy": d[4] or [0, 0, 0, 0, 0], "t": d[5],
                    "p": None if d[6] == "keep" else d[6], "fd": d[7], "lq": d[8] or [0, 0]}
        nuevas.append(tk)
    return nuevas


def base_from_full(full, universo):
    base = {}
    for tk, sec, name, ipsa in universo:
        d = full["data"][tk]
        base[tk] = {"sec": sec, "name": name, "ipsa": bool(ipsa), "m0": d[0], "c": d[1], "dy": d[2], "t": d[3], "p": d[4], "fd": d[5], "lq": d[6] or [0, 0]}
    return base


def fixes(base, yrs):
    """Correcciones manuales conocidas de Yahoo (los datos verificados de datos/verificados.json se aplican después)."""
    if "SOQUICOM" in base:
        if (base["SOQUICOM"]["t"] or 0) > 1000: base["SOQUICOM"]["t"] = 25.23
        if base["SOQUICOM"]["p"] is not None and base["SOQUICOM"]["p"] > 2: base["SOQUICOM"]["p"] = None
    if "PAMPA" in base:  # Yahoo informa sus dividendos en otra moneda
        base["PAMPA"]["dy"] = [0, 0, 0, 0, 0]; base["PAMPA"]["t"] = 0
    for b in base.values():
        if b["p"] is not None and (b["p"] > 2): b["p"] = None


def aplicar_verificados(base, verif, yrs, hoy=None, frescos=None):
    """Reemplaza datos de Yahoo por datos verificados con fuentes primarias (dividendos regulares por año y payout).
    "eventuales": [[fecha de corte, monto], ...] se descuentan del dividendo de los últimos 12 meses mientras la fecha esté en ese período
    (solo si el dato de hoy vino fresco de Yahoo, para no descontarlo dos veces)."""
    for tk, ov in (verif or {}).items():
        if tk.startswith("_") or tk not in base: continue
        b = base[tk]
        for y, val in (ov.get("div") or {}).items():
            if int(y) in yrs: b["dy"][yrs.index(int(y))] = val
        if "po" in ov: b["p"] = ov["po"]
        if hoy and b.get("t") and (frescos is None or tk in frescos):
            for f, monto in ov.get("eventuales") or []:
                if 0 <= (hoy - datetime.date.fromisoformat(f)).days < 365: b["t"] = round(max(0.0, b["t"] - monto), 4)


# ---------------------------------------------------------------- deuda: escalas por sector (según clasificadoras de riesgo)
# (umbral con puntaje completo, umbral con puntaje cero) para deuda neta / EBITDA
ESCALAS = {
    "agua y eléctricas reguladas": (3.5, 6.0, {"AGUAS-A", "IAM", "ESVAL-C", "ESSBIO-C", "CGE", "ENELDXCH", "EDELMAG"}),
    "generación eléctrica": (2.0, 3.5, {"ENELGXCH", "ENELCHILE", "COLBUN", "ECL", "ENELAM"}),
    "malls": (4.5, 8.0, {"MALLPLAZA", "PARAUCO", "CENCOMALLS"}),
    "retail": (2.0, 3.5, {"FALABELLA", "CENCOSUD", "RIPLEY", "SMU", "FORUS", "HITES", "TRICOT"}),
    "bebidas y consumo": (1.5, 3.0, {"ANDINA-A", "ANDINA-B", "CCU", "EMBONOR-A", "EMBONOR-B", "CONCHATORO", "CAROZZI", "WATTS", "IANSA", "VSPT", "SANTA RITA", "EMILIANA"}),
}
ESCALA_GENERAL = (2.0, 5.0)
HOLDINGS = {"QUINENCO", "ANTARCHILE", "ALMENDRAL", "BANVIDA", "INVERCAP", "MARINSA", "POTASIOS-A", "CIC", "MINERA",
            "AAISA", "PASUR", "GASCOINV", "ESPANOLA", "NAVARINO", "QUILICURA", "TRICAHUE", "POTASIOS-B"}


def escala(tk):
    for nombre, (lo, hi, tks) in ESCALAS.items():
        if tk in tks: return nombre, lo, hi
    return "general", ESCALA_GENERAL[0], ESCALA_GENERAL[1]


def debt_info(r):
    """Devuelve {t, x, lo, hi, dir, lbl}: dir 'down' = menos es mejor; 'up' = más es mejor; 'mid' = neutro."""
    ov = r.get("_ovd")
    nombre, lo, hi = escala(r["tk"])
    if ov and ov.get("t") == "ltv":
        x = ov["x"]; return {"t": "ltv", "x": x, "lo": .20, "hi": .45, "dir": "down", "lbl": f"Holding: deuda neta = {nf(x * 100, 0)}% del valor (dato verificado; ≤20% = máximo)"}
    if ov and ov.get("t") == "nd":
        x = ov["x"]; return {"t": "nd", "x": x, "lo": lo, "hi": hi, "dir": "down", "lbl": f"Deuda neta = {nf(x, 1)} veces el EBITDA (dato verificado; escala {nombre}: ≤{nf(lo, 1)}x máximo, ≥{nf(hi, 1)}x cero)"}
    d = r["_fd"]
    if r["_sec2"] == "Banca" or r["sec"] == "Banca":
        if d and d[3] and d[4] and d[3] > 0 and d[4] > 0:
            x = d[3] / d[4]; return {"t": "cap", "x": x, "lo": .06, "hi": .10, "dir": "up", "lbl": f"Patrimonio = {nf(x * 100, 1)}% de los activos (≥10% máximo, ≤6% cero)"}
        return {"t": "na", "lbl": "Sin dato"}
    if r["tk"] in HOLDINGS or r["tk"] in FINS:
        return {"t": "hold", "dir": "mid", "lbl": "Holding: la deuda consolidada no es comparable (puntaje neutro)"}
    if not d: return {"t": "na", "lbl": "Sin dato"}
    cash, debt, eb, roa, roe, de = d
    if debt is not None and cash is not None and debt <= cash:
        return {"t": "nd", "x": -1, "lo": lo, "hi": hi, "dir": "down", "lbl": "Tiene más caja que deuda"}
    if eb is None:
        if de is not None: return {"t": "de", "x": de / 100, "lo": .5, "hi": 1.5, "dir": "down", "lbl": f"Deuda = {nf(de, 0)}% del patrimonio (≤50% máximo, ≥150% cero)"}
        return {"t": "nd", "x": -1, "lo": lo, "hi": hi, "dir": "down", "lbl": "Sin deuda"} if debt == 0 else {"t": "na", "lbl": "Sin dato"}
    if eb <= 0: return {"t": "neg", "lbl": "EBITDA negativo"}
    if debt is None:  # Yahoo a veces no trae la deuda: se usa deuda/patrimonio si existe
        if de is not None: return {"t": "de", "x": de / 100, "lo": .5, "hi": 1.5, "dir": "down", "lbl": f"Deuda = {nf(de, 0)}% del patrimonio (≤50% máximo, ≥150% cero)"}
        return {"t": "na", "lbl": "Sin dato"}
    x = (debt - (cash or 0)) / eb  # sin dato de caja se usa la deuda bruta (más exigente)
    return {"t": "nd", "x": x, "lo": lo, "hi": hi, "dir": "down", "lbl": f"Deuda neta = {nf(x, 1)} veces el EBITDA (escala {nombre}: ≤{nf(lo, 1)}x máximo, ≥{nf(hi, 1)}x cero)"}


def debt_pts(r, mx=11):
    i = r.get("dx") or debt_info(r)
    if i.get("dir") == "down": return mx * (1 - clamp(i["x"], i["lo"], i["hi"]))
    if i.get("dir") == "up": return mx * clamp(i["x"], i["lo"], i["hi"])
    if i.get("dir") == "mid": return mx / 2
    return 0


# ---------------------------------------------------------------- cálculos
def fund_metrics(tk, f, fd, sec, po, ov=None):
    """Crecimiento de utilidades (pendiente ÷ promedio, con los años cerrados más los últimos 12 meses), cobertura del dividendo con caja y ROE."""
    eg = cov = None
    pts = (f or {}).get("ni", [])
    if ov and "ni" in ov: pts = ov["ni"] or []
    ni = [v for _, v in pts]
    xs = list(range(len(ni)))
    ttm = ((f or {}).get("ttm") or [None])[-1]
    if ttm and pts and len(ni) >= 2 and ttm[1] is not None:
        # utilidad de los últimos 12 meses: se agrega como un punto más, ubicado según los meses que pasaron desde el último cierre anual
        try:
            d1 = datetime.date.fromisoformat(str(pts[-1][0])[:10]); d2 = datetime.date.fromisoformat(str(ttm[0])[:10])
            meses = (d2.year - d1.year) * 12 + d2.month - d1.month
            if 0 < meses < 12: xs.append(len(ni) - 1 + meses / 12); ni = ni + [ttm[1]]
        except ValueError:
            pass
    if len(ni) >= 3:
        m, b, _ = lin(xs, ni); av = sum(ni) / len(ni)
        eg = round(max(-1.0, min(1.0, m / av)), 4) if av > 0 else -1.0
    fin = sec == "Banca" or tk in FINS
    if fin:  # en bancos y financieras el flujo de caja no sirve: se usa utilidad ÷ dividendo (1 / payout)
        cov = round(1 / po, 4) if po and po > 0 else None
    else:
        fcf = [v for _, v in (f or {}).get("fcf", [])][-2:]; dp = [abs(v) for _, v in (f or {}).get("dp", [])][-2:]
        if fcf and dp and sum(dp) > 0: cov = round((sum(fcf) / len(fcf)) / (sum(dp) / len(dp)), 4)
    roe = fd[4] if fd and len(fd) > 4 else None
    if ov and "roe" in ov: roe = ov["roe"]
    return eg, cov, roe


def rend_hist(v, d, m0, s=0):
    """Rendimiento promedio 2022-2025 (dividendo regular del año ÷ precio promedio de ese año). None si falta historia."""
    Y = (m0 + len(v) - 1) // 12                      # año actual; d[k] es el año Y-5+k
    ys = []
    for k in range(1, 5):                            # se omite el primer año (casi sin meses de precio)
        pr = [x for i, x in enumerate(v) if (m0 + i) // 12 == Y - 5 + k and x and i >= s]
        if len(pr) >= 6: ys.append(d[k] / (sum(pr) / len(pr)))
    return sum(ys) / len(ys) if len(ys) >= 2 and sum(ys) > 0 else None


def compute(base, fund=None, verif=None):
    rows = []
    for tk, b in base.items():
        ov = (verif or {}).get(tk) or {}
        v = [float(x) for x in b["c"]]
        s = max(0, INICIO[tk] - b["m0"]) if tk in INICIO else 0  # solo se usa la historia desde esa fecha
        xs = list(range(s, len(v))); ys = [v[i] for i in xs]
        pm, pb, pr = lin(xs, ys)
        if min(ys) > 0:
            k, a, _ = lin(xs, [math.log(y) for y in ys]); g = math.exp(12 * k) - 1; tend = math.exp(a + k * (len(v) - 1))
        else:
            k = a = 0; g = 0; tend = v[-1]
        rl = pm * (len(v) - 1) + pb  # valor de hoy en la recta del precio (la línea del gráfico de cada ficha)
        if rl > 0: tend = rl  # el precio "vs. recta" se mide contra esta recta (criterio de compra de Franco)
        d = [float(x) for x in b["dy"]]
        dm, db, dr = lin([1, 2, 3, 4, 5], d); dav = sum(d) / 5
        if dav > 0:
            res = [d[i] - (dm * (i + 1) + db) for i in range(5)]; rcv = math.sqrt(sum(e * e for e in res) / 5) / dav
        else: rcv = 9
        last = v[-1]; yt = (b["t"] or 0) / last if last else 0
        yh = rend_hist(v, d, b["m0"], s)
        sv = v[s:]; flat = sum(1 for i in range(1, len(sv)) if sv[i] == sv[i - 1]) / (len(sv) - 1)
        po = b["p"]
        sec = SECTOR_FIX.get(tk, b["sec"])
        r = dict(tk=tk, sec=b["sec"], name=b["name"], ipsa=b["ipsa"], pm=round(pm, 4), pb=round(pb, 4), pr=round(pr, 4), g=round(g, 4),
                 dm=round(dm, 4), db=round(db, 4), dr=round(dr, 4), dav=round(dav, 4), rcv=round(rcv, 4), yt=round(yt, 4),
                 po=None if po is None else round(po, 4), last=last, v=b["c"], d=b["dy"], t=b["t"], s=s, flat=round(flat, 4), liq=flat <= 0.4,
                 yh=None if yh is None else round(yh, 5))
        r["eg"], r["cov"], r["roe"] = fund_metrics(tk, (fund or {}).get(tk), b["fd"], b["sec"], po, ov)
        r["_sec2"] = sec; r["_mv"] = (b["lq"] or [0, 0])[1]; r["_fd"] = b["fd"]; r["_tend"] = tend; r["_tendx"] = math.exp(a + k * (len(v) - 1)) if min(ys) > 0 else v[-1]; r["_k"] = k; r["_ovd"] = ov.get("deuda")
        r["dx"] = debt_info(r)
        if ov.get("nota"):
            r["vf"] = ov["nota"]
            if ov.get("fuente"): r["vfu"] = ov["fuente"]
        rows.append(r)
    return rows


# --- puntaje (idéntico al de la página)
def pay_high(p, mx=10): return mx * (0 if p is None or p <= 0 or p > 1 else .4 if p > .90 else .75 if p > .75 else 1 if p >= .40 else .5 if p >= .30 else .15 if p >= .20 else 0)


def chw(r): return (r["yt"] or 0) + (max(-0.1, min(0.10, r["dm"] / r["dav"])) if r["dav"] > 0 else 0)


def precio_pts(r):
    """Crecimiento firme del precio: hasta +8 si sube rápido y parejo; si la recta va a la baja, resta hasta 8 (cae 10% al año o más, de forma pareja)."""
    if r["g"] < 0 and r["pr"] < 0: return -8 * clamp(-r["g"], 0, .10) * -r["pr"]
    return 8 * clamp(r["g"], 0, .25) * max(0.0, r["pr"])


def score_crec(r):
    S = [precio_pts(r),                       # crecimiento firme del precio (tendencia × crecimiento)
         4 * (r["dr"] + 1) / 2 if r["dav"] > 0 else 0,                            # tendencia dividendo
         5 * clamp(r["dm"] / r["dav"], 0, .20) if r["dav"] > 0 else 0,            # crecimiento dividendo
         pay_high(r["po"]),                                                     # % de pago sano (10) — salud financiera
         6 * clamp(0.6 - r["rcv"], 0, 0.6),                                     # constancia
         7 * clamp(chw(r), .05, .17),                                           # rendimiento + crecimiento
         debt_pts(r, 14),                                                       # deuda (14) — salud financiera
         8 * clamp(r["eg"], 0, .15) if r.get("eg") is not None else 0,          # crecimiento de utilidades
         6 * clamp(r["roe"], .05, .20) if r.get("roe") is not None else 0,      # ROE
         9 * clamp(r["cov"], .8, 1.5) if r.get("cov") is not None else 0,       # cobertura del dividendo con caja (9) — salud financiera
         3 * clamp(math.log10(max(r["_mv"], 1)), math.log10(5e6), 9),          # liquidez
         1.25 * (r["fut"] - 1) if r.get("fut") else 2.5,                        # perspectivas del negocio (1-5 → 0-5; sin evaluación = 2,5)
         3 * clamp(rend_rel(r), .7, 1.3),                                       # rendimiento de hoy vs. su promedio 2022-2025
         12 * clamp(r["yt"] or 0, .02, .08)]                                    # rendimiento actual (12 meses): 2% = 0; 8% o más = 12
    return S, sum(S)


def rend_rel(r):
    """Rendimiento de hoy (último dividendo anual ÷ precio) dividido por su promedio 2022-2025; 0 si no hay datos."""
    d = r["d"][-1] if r.get("d") else 0
    return (d / r["last"]) / r["yh"] if r.get("yh") and r["last"] and d > 0 else 0


CRIT = ["Crecimiento firme del precio", "Tendencia dividendo", "Crecimiento dividendo", "% de pago sano", "Constancia",
        "Rendimiento + crecimiento", "Deuda", "Crecimiento de utilidades", "ROE", "Cobertura con caja", "Liquidez", "Perspectivas del negocio", "Rendimiento vs. su historia", "Rendimiento actual"]


_RADAR_F = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datos", "radar.json")
RADAR = set(json.load(open(_RADAR_F))) if os.path.exists(_RADAR_F) else set()  # acciones que Franco sigue de cerca


def aplicar_persp(rows, persp):
    """Agrega a cada fila la nota de perspectivas del negocio (fut 1-5), su razón (futr) y la fuente (futf)."""
    for r in rows:
        p = persp.get(r["tk"]) if not r["tk"].startswith("_") else None
        r["fut"], r["futr"], r["futf"] = (p["n"], p["r"], p.get("f")) if p else (None, None, None)
        if p and p.get("fo"): r["_fo"] = p["fo"]   # fortalezas: se muestran en las tarjetas del informe (no van en ROWS)
        if p and p.get("de"): r["_de"] = p["de"]   # debilidades
    return rows


# Acciones que se incluyen en el ranking aunque no cumplan el filtro de liquidez (Franco las tiene en cartera).
FORZAR = {"MINERA", "SOQUICOM"}


def rank(rows):
    ok = [r for r in rows if (r["liq"] and r["_mv"] >= 5e6) or r["tk"] in FORZAR]
    for r in rows: r["_S"], r["_T"] = score_crec(r); r["_rk"] = None
    for i, r in enumerate(sorted(ok, key=lambda r: -r["_T"])): r["_rk"] = i + 1
    return sorted(ok, key=lambda r: r["_rk"])


# ---------------------------------------------------------------- páginas
def label(m): return f"{MESES[m % 12]} {m // 12}"


WEB_HEAD = '<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'


def patch_page(html, rows, liq, debt, m0, yrs, fecha_txt, informe_block=None, nav=None, vivo=""):
    html = replace_js(html, "ROWS", rows)
    if "const LIQ = " in html: html = replace_js(html, "LIQ", liq)
    if "const DEBT = " in html: html = replace_js(html, "DEBT", debt)
    html = re.sub(r"const label = i => \{ const t = \d+ \+ i; return MES\[t % 12\] \+ \" \" \+ \(\d{4} \+",
                  f'const label = i => {{ const t = {m0 % 12} + i; return MES[t % 12] + " " + ({m0 // 12} +', html)
    html = re.sub(r"String\(\d{4}\+i\)", f"String({yrs[0]}+i)", html)
    html = re.sub(r'(<div class="eyebrow">[^<·]*· )\d+ acciones', lambda m: f"{m.group(1)}{len(rows)} acciones", html)
    html = re.sub(r"(dividendo anual \(|dividendo )20\d\d–20\d\d", lambda m: f"{m.group(1)}{yrs[0]}–{yrs[-1]}", html)
    html = re.sub(r"[a-z]{3} 20\d\d – [a-z]{3} 20\d\d", f"{label(m0)} – {label(m0 + N - 1)}", html)
    html = re.sub(r"consultados el [0-9]{1,2} de [a-z]+ de 20\d\d( a las \d{1,2}:\d\d)?", f"consultados el {fecha_txt}", html)
    if informe_block is not None:  # versión web: documento completo + informe + navegación
        if not html.lstrip().lower().startswith("<!doctype"): html = WEB_HEAD + html + "</html>"
        html = re.sub(r"<!--NAV-->.*?<!--/NAV-->", "", html, flags=re.S)
        html = re.sub(r"<!--INFORME-->.*?<!--/INFORME-->", "", html, flags=re.S)
        html = re.sub(r"<!--VIVO-->.*?<!--/VIVO-->", "", html, flags=re.S)
        html = html.replace('<div class="wrap">', '<div class="wrap">' + (nav or ""), 1)
        html = html.replace("</header>", "</header>" + vivo + informe_block, 1)
    return html


def clean(r): return {k: v for k, v in r.items() if not k.startswith("_")}


# ---------------------------------------------------------------- orden de compra entre las candidatas
SMAX = [8, 4, 5, 10, 6, 7, 14, 8, 6, 9, 3, 5, 3, 12]  # suma 100
SALUD = (3, 6, 9)  # % de pago sano + deuda + cobertura con caja = 33 pts
SALUD_MIN = 0.6    # bajo 60% de salud no se recomienda comprar


def salud(r): return sum(r["_S"][i] for i in SALUD) / sum(SMAX[i] for i in SALUD)
def salud_txt(x): return "buena" if x >= 0.8 else "regular" if x >= SALUD_MIN else "débil"
FUERTE = ["el precio crece firme", "el dividendo tiene tendencia al alza", "el dividendo viene creciendo", "reparte un % sano de sus utilidades",
          "paga dividendos con constancia", "buen rendimiento más crecimiento", "deuda acotada para su sector", "utilidades creciendo",
          "ROE alto", "el dividendo está cubierto con caja", "se transa mucho", "buenas perspectivas para el negocio", "rinde más que su promedio histórico", "alto rendimiento actual"]
DEBIL = ["el precio no crece firme", "el dividendo no muestra tendencia clara", "el dividendo crece poco", "reparte un % de utilidades fuera del rango sano",
         "dividendo irregular", "rendimiento bajo", "deuda alta para su sector", "utilidades que no crecen",
         "ROE bajo", "la caja no cubre bien el dividendo", "se transa poco", "el negocio enfrenta riesgos a futuro", "rinde menos que su promedio histórico (precio exigente)", "rinde poco hoy"]


def prioridad(T, dev, mv, devx=None):
    """Orden de compra: puntaje + premio por estar bajo su recta (hasta +10 pts con 20% de descuento) − 3 si se transa poco."""
    d = dev if devx is None else (dev + devx) / 2  # descuento combinado: recta del gráfico y tendencia exponencial
    return T + 50 * min(max(-d, 0), 0.20) - (3 if mv < 1e8 else 0)


COMISION = 0.00595  # Banchile: 0,5% + IVA


def px_txt(v): return "$" + nf(v, 0 if v >= 100 else 2)


def compra(r):
    """(precio límite sugerido = último precio, tope de la regla de compra, acciones por bloque de $1M; la comisión se paga aparte)."""
    lim = r["last"]
    topes = [x for x in (r.get("_tend"), (r.get("_tendx") or 0) * 1.05) if x]
    tope = max(lim, min(topes)) if topes else lim
    return lim, tope, int(1_000_000 / lim) if lim else 0  # Franco compra $1M exacto; la comisión va aparte


IAM_AA = 3.0657  # acciones de Aguas Andinas por cada acción de IAM
IAM_DESC = 0.12  # regla de Franco: IAM solo si cotiza al menos 12% bajo el valor de sus acciones de Aguas Andinas


def filtro_iam(cand, ok):
    """Saca a IAM de las candidatas si no cumple la regla del descuento frente a Aguas Andinas; devuelve (candidatas, nota)."""
    iam = next((r for r in cand if r["tk"] == "IAM"), None)
    aa = next((r for r in ok if r["tk"] == "AGUAS-A"), None)
    if not iam or not aa or not aa["last"]: return cand, ""
    d = iam["last"] / (aa["last"] * IAM_AA) - 1
    if d <= -IAM_DESC: return cand, ""
    return [r for r in cand if r is not iam], (f"IAM queda fuera: cotiza solo {nf(abs(d) * 100, 1)}% {'bajo' if d < 0 else 'sobre'} el valor de sus acciones de Aguas Andinas "
                                               f"y tu regla pide al menos {nf(IAM_DESC * 100, 0)}% (con Aguas Andinas a {px_txt(aa['last'])}, IAM cumpliría a {px_txt(aa['last'] * IAM_AA * (1 - IAM_DESC))} o menos).")


CAL_MIN = 60  # puntaje mínimo para considerar "buena" una acción


def descuento(r):
    """Descuento promedio frente a la recta de precio y la tendencia exponencial (0 si está cara)."""
    return max(0.0, -(r["_dev"] + r["_devx"]) / 2)


def oportunidad(r):
    """Buena y a buen precio: 60% calidad (puntaje del ranking) + 40% precio (descuento; 25% o más = 100). Resta 3 si se transa poco."""
    return 0.6 * r["_T"] + 40 * min(descuento(r), 0.25) / 0.25 - (3 if r["_mv"] < 1e8 else 0)


def es_buena(r):
    """Calidad mínima: puntaje ≥ 60, salud financiera ≥ 60%, perspectivas ≥ 3/5 (o sin evaluar) y recta de precio al alza."""
    return r["_T"] >= CAL_MIN and salud(r) >= SALUD_MIN and (r.get("fut") or 3) >= 3 and r["_S"][0] >= 0


def ordenar_cand(cand):
    return sorted(cand, key=lambda r: -oportunidad(r))


def razones(r):
    """(por qué comprarla, ojo) a partir de los criterios del puntaje."""
    S = r["_S"]; frac = [S[i] / SMAX[i] for i in range(len(SMAX))]
    pq = []
    def vs(x, que):
        return f"{nf(abs(x) * 100, 0)}% {'bajo' if x < 0 else 'sobre'} su {que}" if abs(x) >= 0.005 else f"en línea con su {que}"
    dv, dx = r["_dev"], r.get("_devx", r["_dev"])
    nota = ("precio con descuento" if dv <= -0.05 and dx <= 0 else "precio justo" if dv <= 0 and dx <= 0.05
            else "levemente cara" if dv <= 0.05 and dx <= 0.10 else "cara: mejor esperar una baja")
    pq.append(f"cotiza {vs(dv, 'recta de precio de 5 años')} y {vs(dx, 'tendencia exponencial')} ({nota})")
    fuertes = sorted([i for i in list(range(10)) + [11, 12, 13] if frac[i] >= (0.75 if i == 11 else 0.85)], key=lambda i: -SMAX[i])[:3]
    if fuertes: pq.append(", ".join(FUERTE[i] for i in fuertes))
    pq.append(f"rinde {nf(r['yt'] * 100, 1)}% en 12 meses")
    debiles = sorted([i for i in range(len(SMAX)) if frac[i] < 0.4], key=lambda i: frac[i] * SMAX[i] - SMAX[i])[:2]
    ojo = [("el precio va a la baja (recta negativa: tu criterio de venta)" if i == 0 and S[0] < 0 else DEBIL[i]) for i in debiles]
    if r["_mv"] < 1e8 and DEBIL[10] not in ojo: ojo.append(DEBIL[10])
    if salud(r) < SALUD_MIN: ojo.insert(0, f"salud financiera débil ({nf(salud(r) * 33, 1)}/33)")
    return "; ".join(pq), ", ".join(ojo)


# ---------------------------------------------------------------- informe
def tramo(dev):
    if dev <= -0.05: return "bajo su recta"
    if dev <= 0.10: return "cerca de su recta"
    if dev <= 0.25: return "sobre su recta"
    return "muy sobre su recta"


def es_cand(r):
    """Candidata: precio en o bajo la recta del gráfico y a no más de 5% sobre la tendencia exponencial de 5 años."""
    return r["_dev"] <= 0 and r["_devx"] <= 0.05


def es_cara(r):
    return r["_dev"] > 0.05 or r["_devx"] > 0.10


def set_dev(ok):
    for r in ok:
        r["_dev"] = r["last"] / r["_tend"] - 1 if r["_tend"] else 0
        r["_devx"] = r["last"] / r["_tendx"] - 1 if r.get("_tendx") else r["_dev"]


def picks(ok):
    """Candidatas: buenas (es_buena) y a buen precio (es_cand), las 5 de mayor oportunidad; caras: entre las 12 mejores del ranking."""
    return ordenar_cand([r for r in ok if es_buena(r) and es_cand(r)]), [r for r in ok[:12] if es_cara(r)]


def cambio(prev_rank, r, pos):
    p = prev_rank.get(r["tk"])
    return "nueva" if p is None else ("=" if p == pos else (f"▲{p - pos}" if p > pos else f"▼{pos - p}"))


def tier(mv): return "alta" if mv >= 1e9 else "media" if mv >= 1e8 else "baja"
def sgn_pct(x): return ("+" if x >= 0 else "−") + nf(abs(x) * 100, 0) + "%"


def informe(ok, prev_rank, fecha_txt, sin_datos):
    set_dev(ok)
    cand, caras = picks(ok)
    cand, nota_iam = filtro_iam(cand, ok)
    cand = cand[:5]
    L = [f"## Ranking de dividendos — {fecha_txt}", ""]
    L.append("**Top 10 (modo Crecimiento, con requisito de liquidez)**")
    L.append("")
    L.append("| # | Acción | Puntaje | Cambio | Precio vs. recta | vs. tendencia | Liquidez |")
    L.append("|---|---|---|---|---|---|---|")
    for r in ok[:10]:
        L.append(f"| {r['_rk']} | {r['tk']}{' (IPSA)' if r['ipsa'] else ''} | {nf(r['_T'], 1)} | {cambio(prev_rank, r, r['_rk'])} | {sgn_pct(r['_dev'])} ({tramo(r['_dev'])}) | {sgn_pct(r['_devx'])} | {tier(r['_mv'])} |")
    L.append("")
    L.append("**Candidatas para comprar hoy: buenas y a buen precio, en orden de compra** (calidad mínima: puntaje ≥ 60, salud financiera ≥ 60%, perspectivas ≥ 3/5 y recta de precio al alza; precio en o bajo su recta de 5 años y a no más de 5% sobre su tendencia; orden por oportunidad = 60% calidad + 40% descuento, con 25% de descuento como máximo):")
    if cand:
        for i, r in enumerate(ordenar_cand(cand)):
            pq, ojo = razones(r)
            lim, tope, n = compra(r)
            L.append(f"{i + 1}. **{r['tk']}** (oportunidad {nf(oportunidad(r), 1)}: calidad {nf(r['_T'], 1)}, puesto {r['_rk']}, descuento {nf(descuento(r) * 100, 0)}%). Compra: orden límite {px_txt(lim)} (~{nf(n, 0)} acciones por $1M; comisión aparte, ~$5.950); "
                     f"no pagar más de {px_txt(tope)}. Salud financiera {nf(salud(r) * 33, 1)}/33 ({salud_txt(salud(r))}). Por qué: {pq}." + (f" Ojo: {ojo}." if ojo else ""))
    else:
        L.append("- Ninguna hoy: las mejor rankeadas están sobre su recta de precio.")
    if nota_iam: L.append(f"- {nota_iam}")
    radar = ordenar_cand([r for r in ok if r["tk"] in RADAR and r not in cand])
    if radar:
        L.append("")
        L.append("**En tu radar** (no cumplen hoy la regla de candidatas):")
        for r in radar:
            pq, ojo = razones(r)
            L.append(f"- **{r['tk']}** ({nf(r['_T'], 1)} pts, puesto {r['_rk']}). Por qué: {pq}." + (f" Ojo: {ojo}." if ojo else ""))
    if caras:
        L.append("")
        L.append("**Buenas, pero caras hoy (mejor esperar una baja):** " + ", ".join(f"{r['tk']} ({sgn_pct(r['_dev'])})" for r in caras))
    entran = [r["tk"] for r in ok[:10] if prev_rank.get(r["tk"], 99) > 10]
    salen = [tk for tk, p in prev_rank.items() if p <= 10 and tk not in {r["tk"] for r in ok[:10]}]
    if prev_rank and (entran or salen):
        L.append("")
        L.append("**Cambios en el top 10:** " + ("entran " + ", ".join(entran) if entran else "") + ("; " if entran and salen else "") + ("salen " + ", ".join(salen) if salen else ""))
    if sin_datos:
        L.append("")
        L.append("Sin datos nuevos hoy (se mantuvo el dato anterior): " + ", ".join(sin_datos) + ".")
    L.append("")
    L.append("_Análisis de datos pasados con tus criterios; no es una recomendación de un asesor financiero._")
    return "\n".join(L)


INF_CSS = """<style>
#informe{display:grid;gap:14px;border:1px solid var(--rule);background:var(--surface);border-radius:12px;padding:18px 20px}
#informe h2{margin:0;font-family:var(--display);font-weight:600;font-size:1.5rem}
#informe .sub{color:var(--fg2);font-size:13px;margin:0}
#informe .cands{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
#informe .cand{border:1px solid var(--rule);border-radius:10px;padding:10px 12px;background:var(--bg)}
#informe .cand b{font-size:15px}
#informe .cand .ord{display:block;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:600;margin-bottom:2px}
#informe .cands:not(.radar) .cand:first-child{border-color:var(--fg2)}
#informe .cands.radar .cand{border-style:dashed}
#informe .cands:not(.radar) .cand:first-child .ord{color:var(--fit)}
#informe .cand .pq b{font-size:12.5px;color:var(--fg)}
#informe .cand p.pq{text-align:justify;hyphens:auto;-webkit-hyphens:auto}
#informe .cand .fode{display:grid;gap:6px;margin-top:8px;padding-top:8px;border-top:1px solid var(--grid);font-size:12px;line-height:1.4;color:var(--fg2)}
#informe .cand .fode ul{margin:2px 0 0;padding-left:16px}
#informe .cand .fode li{margin:0 0 2px}
#informe .cand .fode b{font-size:10.5px;letter-spacing:.06em;text-transform:uppercase}
#informe .cand .fode b.fo{color:var(--up)} #informe .cand .fode b.de{color:var(--down)}
#informe .reco{margin:0;padding:10px 12px;border-radius:10px;background:var(--bg);border:1px solid var(--fg2);font-size:14px;line-height:1.5}
#informe .reco small{display:block;margin-top:2px}
#informe .cand p.buy{color:var(--fg);background:var(--surface);border:1px dashed var(--rule);border-radius:8px;padding:6px 8px}
#informe .cand .pts{display:block;font-family:var(--mono);font-size:12.5px;color:var(--fg2);margin-top:2px}
#informe .cand p{margin:6px 0 0;font-size:12.5px;color:var(--fg2);line-height:1.45}
#informe table{border-collapse:collapse;width:100%;font-size:13px}
#informe th,#informe td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);white-space:nowrap}
#informe td.n{font-family:var(--mono);text-align:right}
#informe .tw{overflow-x:auto}
#informe .up{color:var(--up)} #informe .down{color:var(--down)}
#informe .warn{color:var(--fit)}
#informe small{color:var(--muted)}
.topnav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:6px}
.topnav a{font-size:13px;padding:5px 12px;border:1px solid var(--rule);border-radius:999px;color:var(--fg);text-decoration:none}
.topnav a.on{background:var(--fg);color:var(--bg);border-color:var(--fg)}
</style>"""


def esc(s): return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def informe_html(ok, prev_rank, fecha_txt, sin_datos, titulo):
    """Bloque HTML del informe; ok ya ordenado (posición = índice+1 dentro de esta lista)."""
    set_dev(ok)
    pos = {r["tk"]: i + 1 for i, r in enumerate(ok)}
    cand, caras = picks(ok)
    cand, nota_iam = filtro_iam(cand, ok)
    cand = cand[:5]
    H = ["<!--INFORME-->", INF_CSS, '<section id="informe">',
         f'<div><h2>{esc(titulo)}</h2><p class="sub">Actualizado el {esc(fecha_txt)} (hora de Chile) · se actualiza solo varias veces al día hábil</p></div>',
         '<div><b>Candidatas para comprar hoy: buenas y a buen precio</b><p class="sub">Solo acciones <b>buenas</b> (puntaje de al menos 60, salud financiera de al menos 60%, perspectivas de 3/5 o más y recta de precio al alza) que hoy están a <b>buen precio</b> (en o bajo su recta de 5 años y a no más de 5% sobre su tendencia). '
         'Se ordenan por <b>oportunidad</b>: 60% calidad (su puntaje) + 40% precio (descuento promedio frente a su recta y su tendencia; 25% de descuento = máximo). Resta 3 si se transa poco.</p></div>']
    def tarjeta(r, etiqueta):
        pq, ojo = razones(r)
        return (f'<div class="cand"><span class="ord">{etiqueta}</span><b>{esc(r["tk"])}</b><span class="pts">Oportunidad {nf(oportunidad(r), 1)} · calidad {nf(r["_T"], 1)} (#{pos[r["tk"]]}) · descuento {nf(descuento(r) * 100, 0)}%</span>'
                + (lambda c: f'<p class="buy"><b>Compra:</b> orden límite <b>{px_txt(c[0])}</b> · ~{nf(c[2], 0)} acciones por $1M (comisión aparte) · no pagar más de <b>{px_txt(c[1])}</b></p>')(compra(r)) +
                f'<p>Precio {sgn_pct(r["_dev"])} vs. su recta · {sgn_pct(r["_devx"])} vs. su tendencia · rinde {nf(r["yt"] * 100, 1)}%<br>'
                f'Payout {"s/d" if r["po"] is None else nf(r["po"] * 100, 0) + "%"} · liquidez {tier(r["_mv"])}'
                + f'<br>Salud financiera: {nf(salud(r) * 33, 1)}/33 ({salud_txt(salud(r))})'
                + (f'<br>Perspectivas del negocio: {r["fut"]}/5' if r.get("fut") else "")
                + (f'<br>Rinde hoy {nf(r["d"][-1] / r["last"] * 100, 1)}% vs. {nf(r["yh"] * 100, 1)}% promedio 2022–25' if r.get("yh") and r["d"][-1] else "") + '</p>'
                f'<p class="pq"><b>Por qué:</b> {esc(pq[0].upper() + pq[1:])}.</p>'
                + (f'<p class="pq"><span class="warn">Ojo:</span> {esc(ojo)}.</p>' if ojo else "")
                + (('<div class="fode">' + (f'<div><b class="fo">Fortalezas</b><ul>{"".join(f"<li>{esc(x)}</li>" for x in r["_fo"])}</ul></div>' if r.get("_fo") else "")
                    + (f'<div><b class="de">Debilidades</b><ul>{"".join(f"<li>{esc(x)}</li>" for x in r["_de"])}</ul></div>' if r.get("_de") else "") + "</div>")
                   if r.get("_fo") or r.get("_de") else "") + "</div>")
    if cand:
        oc = ordenar_cand(cand)
        H.append('<div class="cands">' + "".join(tarjeta(r, f"{i + 1}ª opción") for i, r in enumerate(oc)) + "</div>")
    else:
        H.append('<p class="sub">Ninguna hoy: las acciones buenas están sobre su recta de precio. Mejor esperar.</p>')
    if nota_iam: H.append(f'<p class="sub">{esc(nota_iam)}</p>')
    radar = ordenar_cand([r for r in ok if r["tk"] in RADAR and r not in cand])
    if radar:
        H.append('<div><b>En tu radar</b><p class="sub">Acciones que sigues aunque hoy no cumplan la regla de candidatas (no están entre las 12 mejores o están sobre su recta). '
                 'Mismo análisis y mismo orden de compra.</p></div>')
        H.append('<div class="cands radar">' + "".join(tarjeta(r, "En tu radar") for r in radar) + "</div>")
    if caras:
        H.append('<p style="margin:0"><b>Buenas, pero caras hoy (mejor esperar una baja):</b> ' + ", ".join(f"{esc(r['tk'])} ({sgn_pct(r['_dev'])})" for r in caras) + "</p>")
    H.append('<div class="tw"><table><thead><tr><th>#</th><th>Acción</th><th>Puntaje</th><th>Cambio vs. día hábil anterior</th><th>Precio vs. recta</th><th>vs. tendencia</th><th>Liquidez</th></tr></thead><tbody>')
    for r in ok[:10]:
        ch = cambio(prev_rank, r, pos[r["tk"]])
        cls = "up" if ch.startswith("▲") else "down" if ch.startswith("▼") else ""
        H.append(f'<tr><td class="n">{pos[r["tk"]]}</td><td>{esc(r["tk"])}{" <small>IPSA</small>" if r["ipsa"] else ""}</td><td class="n">{nf(r["_T"], 1)}</td>'
                 f'<td class="{cls}">{ch}</td><td>{sgn_pct(r["_dev"])} <small>{tramo(r["_dev"])}</small></td><td>{sgn_pct(r["_devx"])}</td><td>{tier(r["_mv"])}</td></tr>')
    H.append("</tbody></table></div>")
    ids = {r["tk"] for r in ok[:10]}
    entran = [r["tk"] for r in ok[:10] if prev_rank.get(r["tk"], 99) > 10]
    salen = [tk for tk, p in prev_rank.items() if p <= 10 and tk not in ids]
    if prev_rank and (entran or salen):
        H.append("<p style='margin:0'><b>Cambios en el top 10:</b> " + ("entran " + ", ".join(entran) if entran else "") + ("; " if entran and salen else "") + ("salen " + ", ".join(salen) if salen else "") + "</p>")
    if sin_datos:
        H.append(f"<small>Sin datos nuevos en esta actualización (se mantuvo el dato anterior): {esc(', '.join(sin_datos))}.</small>")
    H.append("<small>“Precio vs. recta” compara el precio de hoy con la recta de ajuste del precio mensual de los últimos 5 años (la línea del gráfico de cada ficha); “vs. tendencia”, con la curva exponencial de los mismos 5 años. Las candidatas deben cumplir ambas. "
             "Es un análisis de datos pasados con tus criterios, no una recomendación de un asesor financiero.</small>")
    H.append("</section><!--/INFORME-->")
    return "".join(H)


# ---------------------------------------------------------------- panel "Mercado en vivo"
VIVO_CSS = """<style>
#vivo{display:grid;gap:12px;border:1px solid var(--rule);background:var(--surface);border-radius:12px;padding:16px 20px;min-width:0}
#vivo[hidden]{display:none}
#vivo .vh{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:6px 16px}
#vivo h2{margin:0;font-family:var(--display);font-weight:600;font-size:1.5rem}
#vivo .st{font-size:13px;color:var(--fg2);display:flex;align-items:center;gap:8px;flex-wrap:wrap}
#vivo .dot{width:8px;height:8px;border-radius:50%;background:var(--muted);display:inline-block}
#vivo .dot.on{background:var(--up);animation:vpulse 2s infinite}
@keyframes vpulse{50%{opacity:.35}}
#vivo .idx{font-family:var(--mono);font-size:13px;color:var(--fg)}
#vivo .tabs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
#vivo .tabs button{font:inherit;font-size:13px;line-height:1.2;background:var(--bg);border:1px solid var(--rule);border-radius:8px;padding:8px 6px;color:var(--fg2);cursor:pointer;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
#vivo .tabs button:hover{color:var(--fg);border-color:var(--fg2)}
#vivo .tabs button[aria-selected="true"]{color:var(--bg);background:var(--fg);border-color:var(--fg);font-weight:600}
@media (min-width:720px) and (max-width:1099px){#vivo .tabs{grid-template-columns:repeat(6,minmax(0,1fr))}}
@media (max-width:480px){#vivo .tabs button{font-size:12.5px;padding:7px 4px;white-space:normal}}
#vivo .strip{display:grid;grid-auto-flow:column;grid-auto-columns:168px;gap:8px;overflow-x:auto;padding-bottom:6px;scrollbar-width:thin;height:178px;align-items:stretch}
#vivo .strip>p{align-self:center}
#vivo .q{border:1px solid var(--rule);border-radius:10px;padding:9px 11px;background:var(--bg);display:grid;grid-template-rows:auto auto auto 30px auto auto;align-content:start;gap:2px;font-size:12.5px;min-width:0;overflow:hidden}
#vivo .q.tot{grid-template-rows:auto auto auto auto auto auto}
#vivo .q>small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#vivo .q .t{display:flex;justify-content:space-between;gap:6px;align-items:baseline}
#vivo .q b{font-size:14px}
#vivo .q .vk{font-family:var(--mono);font-size:11px;color:var(--muted);white-space:nowrap}
#vivo .q .px{font-family:var(--mono);font-size:15px;color:var(--fg)}
#vivo .q .r{display:flex;justify-content:space-between;gap:6px;color:var(--fg2);white-space:nowrap}
#vivo .q .r span:last-child{font-family:var(--mono)}
#vivo .up{color:var(--up)} #vivo .down{color:var(--down)}
#vivo svg{width:100%;height:30px;display:block}
#vivo small{color:var(--muted)}
#vivo .q.tot{border-color:var(--fg2)}
#vivo form.vlock{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px 8px;align-content:center;border:1px dashed var(--rule);border-radius:10px;padding:10px 12px;background:var(--bg);font-size:12.5px;min-width:0;grid-column:span 2;width:min(352px,100%)}
#vivo form.vlock>b,#vivo form.vlock>small,#vivo form.vlock>label{grid-column:1/-1}
#vivo form.vlock input[type=password]{font:inherit;padding:6px 8px;border:1px solid var(--rule);border-radius:6px;background:var(--surface);color:var(--fg)}
#vivo form.vlock button{font:inherit;font-weight:600;padding:6px 12px;border-radius:6px;border:1px solid var(--fg);background:var(--fg);color:var(--bg);cursor:pointer}
#vivo form.vlock label{display:flex;gap:6px;align-items:center;color:var(--fg2)}
#vivo form.vlock .err{color:var(--down)}
@media (min-width:1100px){
  .wrap:has(#vivo:not([hidden])){grid-template-columns:minmax(0,1fr) minmax(0,1fr);column-gap:32px}
  .wrap:has(#vivo:not([hidden]))>*{grid-column:1/-1}
  .wrap:has(#vivo:not([hidden]))>header{grid-column:1;align-self:center}
  .wrap:has(#vivo:not([hidden]))>#vivo{grid-column:2;align-self:start;padding:14px 16px}
  #vivo .strip{grid-auto-columns:172px}
}
header p,.method div,#informe p,#informe small,#vivo>small{text-align:justify;hyphens:auto;-webkit-hyphens:auto}
#informe .cand p:not(.pq){text-align:left}
</style>"""

VIVO_JS = r"""<script>
(function(){
  const box = document.getElementById("vivo"); if (!box) return;
  const META = JSON.parse(box.dataset.meta);  // [ticker, puesto, puntaje, valor de la recta]
  const byTk = Object.fromEntries(META.map(m => [m[0], m]));
  let Q = null, tab = "cand", MIA = null;  // MIA: posiciones de «Mi cartera» (se descifran en el navegador con la frase)
  const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  async function abrirCartera(pw){
    const r = await fetch("cartera.enc.json?" + Date.now(), {cache: "no-store"}); if (!r.ok) throw new Error("sin-datos");
    const e = await r.json();
    const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(pw), "PBKDF2", false, ["deriveKey"]);
    const key = await crypto.subtle.deriveKey({name: "PBKDF2", hash: "SHA-256", salt: b64(e.salt), iterations: e.it}, base, {name: "AES-GCM", length: 256}, false, ["decrypt"]);
    const d = JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({name: "AES-GCM", iv: b64(e.iv)}, key, b64(e.ct))));
    MIA = d.pos.map(p => ({tk: p.tk, cant: p.cant, total: p.total}));
  }
  async function desbloquear(pw, rec){
    try { await abrirCartera(pw); try { if (rec) sessionStorage.setItem("cartera_pw", pw); } catch (x) {} pinta(); return true; }
    catch (e) { try { sessionStorage.removeItem("cartera_pw"); } catch (x) {} return e && e.message === "sin-datos" ? "sin-datos" : false; }
  }
  try { const g = sessionStorage.getItem("cartera_pw"); if (g) desbloquear(g, true); } catch (e) {}
  function tarjetaMia(){
    if (!MIA) return `<form class="vlock"><b>Tus acciones</b><small>Escribe la frase de «Mi cartera» para ver cómo van hoy. Se descifra solo en tu navegador.</small>` +
      `<input type="password" placeholder="Frase secreta" aria-label="Frase secreta" autocomplete="current-password"><button type="submit">Ver</button><label><input type="checkbox"> Recordar en esta ventana</label><small class="err"></small></form>`;
    const P = MIA.filter(p => Q.q[p.tk]).map(p => { const q = Q.q[p.tk]; return {...p, q, c: chg(q), val: q[0] * p.cant, dia: q[1] ? (q[0] - q[1]) * p.cant : 0}; });
    const val = P.reduce((s, p) => s + p.val, 0), dia = P.reduce((s, p) => s + p.dia, 0), cost = P.reduce((s, p) => s + p.total, 0);
    const $ = v => (v < 0 ? "−$" : "$") + nf(Math.abs(Math.round(v)), 0);
    const res = `<div class="q tot"><div class="t"><b>Tu cartera hoy</b></div><small>${P.length} acciones</small>` +
      `<div class="t"><span class="px ${dia >= 0 ? "up" : "down"}">${dia >= 0 ? "+" : ""}${$(dia)}</span><span class="${dia >= 0 ? "up" : "down"}">${pct(dia / (val - dia || 1))}</span></div>` +
      `<div class="r"><span>Valor</span><span>${$(val)}</span></div><div class="r"><span>vs. lo invertido</span><span class="${val >= cost ? "up" : "down"}">${pct(val / cost - 1)}</span></div>` +
      `<div class="r"><span>Sube / baja</span><span>${P.filter(p => p.c > 0).length} / ${P.filter(p => p.c < 0).length}</span></div></div>`;
    return res + P.sort((a, b) => b.dia - a.dia).map(p => { const m = byTk[p.tk] || [];
      return `<div class="q"><div class="t"><b>${p.tk}</b><span class="vk">${m[1] ? "#" + m[1] : ""}</span></div><small>${p.cant.toLocaleString("es-CL")} acciones · ${$(p.val)}</small>` +
        `<div class="t"><span class="px">$${pxf(p.q[0])}</span><span class="${p.c >= 0 ? "up" : "down"}">${pct(p.c)}</span></div>` + spark(p.q[4], p.q[1], p.c >= 0) +
        `<div class="r"><span>Hoy</span><span class="${p.dia >= 0 ? "up" : "down"}">${p.dia >= 0 ? "+" : ""}${$(p.dia)}</span></div>` +
        `<div class="r"><span>vs. tu compra</span><span class="${p.val >= p.total ? "up" : "down"}">${pct(p.val / p.total - 1).replace(/,\d\d%/, "%")}</span></div></div>`; }).join("");
  }
  const nf = (v, d) => v.toLocaleString("es-CL", {minimumFractionDigits: d, maximumFractionDigits: d});
  const pct = x => (x >= 0 ? "+" : "−") + nf(Math.abs(x) * 100, 2) + "%";
  const pxf = v => nf(v, v >= 1000 ? 0 : v >= 10 ? 1 : 2);
  const mm = v => v == null ? "s/d" : v >= 1e9 ? "$" + nf(v / 1e9, 1) + " mil mill." : v >= 1e6 ? "$" + nf(v / 1e6, 0) + " mill." : "$" + nf(v / 1e3, 0) + " mil";
  const chg = q => q[1] ? q[0] / q[1] - 1 : 0;
  function abierta(){
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {timeZone: "America/Santiago", weekday: "short", hour: "numeric", minute: "numeric", hourCycle: "h23"}).formatToParts(new Date()).map(x => [x.type, x.value]));
    const m = +p.hour * 60 + +p.minute;
    return !["Sat", "Sun"].includes(p.weekday) && m >= 570 && m < 960;
  }
  function spark(s, prev, up){
    if (!s || s.length < 2) return "";
    const lo = Math.min(...s, prev || Infinity), hi = Math.max(...s, prev || -Infinity), r = hi - lo || 1;
    const y = v => (28 - (v - lo) / r * 26).toFixed(1);
    const pts = s.map((v, i) => (i / (s.length - 1) * 100).toFixed(1) + "," + y(v)).join(" ");
    const base = prev ? `<line x1="0" x2="100" y1="${y(prev)}" y2="${y(prev)}" stroke="var(--muted)" stroke-dasharray="2 2" stroke-width="1" vector-effect="non-scaling-stroke"/>` : "";
    return `<svg viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true">${base}<polyline points="${pts}" fill="none" stroke="var(${up ? "--up" : "--down"})" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function lista(){
    const con = META.filter(m => Q.q[m[0]]);
    const rk = con.filter(m => m[1]).sort((a, b) => a[1] - b[1]);
    const dev = m => m[3] ? Q.q[m[0]][0] / m[3] - 1 : null;
    if (tab === "top") return rk.slice(0, 12);
    if (tab === "cand") {  // buenas y a buen precio, por oportunidad (60% calidad + 40% descuento) con el precio de este momento
      const dx = m => m[6] ? Q.q[m[0]][0] / m[6] - 1 : dev(m), desc = m => Math.max(0, -(dev(m) + dx(m)) / 2);
      const op = m => 0.6 * m[2] + 40 * Math.min(desc(m), 0.25) / 0.25 - (m[4] ? 3 : 0);
      return rk.filter(m => m[7] && dev(m) != null && dev(m) <= 0 && dx(m) <= 0.05).sort((a, b) => op(b) - op(a)).slice(0, 5);
    }
    if (tab === "alzas") return con.slice().sort((a, b) => chg(Q.q[b[0]]) - chg(Q.q[a[0]])).slice(0, 12);
    if (tab === "bajas") return con.slice().sort((a, b) => chg(Q.q[a[0]]) - chg(Q.q[b[0]])).slice(0, 12);
    return con.slice().sort((a, b) => (Q.q[b[0]][2] || 0) - (Q.q[a[0]][2] || 0)).slice(0, 12);
  }
  function pinta(){
    if (!Q) return;
    const ix = Q.q["^IPSA"], on = abierta();
    const t = new Date(Math.max(...Object.values(Q.q).map(q => q[3] || 0)) * 1000);
    const hora = t.toLocaleString("es-CL", {timeZone: "America/Santiago", weekday: "short", hour: "2-digit", minute: "2-digit"});
    box.querySelector(".st").innerHTML = `<span><span class="dot${on ? " on" : ""}"></span> ${on ? "Bolsa abierta" : "Bolsa cerrada"} · último dato ${hora}</span>` +
      (ix ? ` · <span class="idx">IPSA ${nf(ix[0], 2)} <span class="${chg(ix) >= 0 ? "up" : "down"}">${pct(chg(ix))}</span></span>` : "");
    if (tab === "mia") {
      const st = box.querySelector(".strip"); st.innerHTML = tarjetaMia();
      const f = st.querySelector("form.vlock");
      if (f) f.onsubmit = async ev => { ev.preventDefault(); const pw = f.querySelector("input[type=password]").value; if (!pw) return;
        f.querySelector("button").disabled = true; const ok = await desbloquear(pw, f.querySelector("input[type=checkbox]").checked);
        if (ok !== true) { f.querySelector("button").disabled = false; f.querySelector(".err").textContent = ok === "sin-datos" ? "Aún no hay datos de la cartera." : "Frase incorrecta."; } };
      return;
    }
    const L = lista();
    box.querySelector(".strip").innerHTML = L.length ? L.map((m, i) => {
      const q = Q.q[m[0]], c = chg(q), d = m[3] ? q[0] / m[3] - 1 : null;
      return `<div class="q"><div class="t"><b>${m[0]}</b><span class="vk">${tab === "cand" ? (i + 1) + "ª" : m[1] ? "#" + m[1] : ""}</span></div><small>${m[1] ? nf(m[2], 1) + " pts" + (tab === "cand" ? " · #" + m[1] + " del ranking" : "") : "sin puesto en el ranking"}</small>` +
        `<div class="t"><span class="px">$${pxf(q[0])}</span><span class="${c >= 0 ? "up" : "down"}">${pct(c)}</span></div>` +
        spark(q[4], q[1], c >= 0) +
        (tab === "cand" && m[5] ? `<div class="r"><span>Comprar hasta</span><span>$${pxf(m[5])}</span></div>` : `<div class="r"><span>Monto</span><span>${mm(q[2])}</span></div>`) +
        (d != null ? `<div class="r"><span>vs. recta</span><span class="${d <= 0 ? "up" : d > 0.10 ? "down" : ""}">${Math.round(d * 100) === 0 ? "0%" : (d > 0 ? "+" : "−") + Math.abs(Math.round(d * 100)) + "%"}</span></div>` : "") + `</div>`;
    }).join("") : `<p class="sub" style="margin:0">Ninguna en este momento.</p>`;
  }
  box.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
    tab = b.dataset.k; box.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-selected", x === b)); pinta(); box.querySelector(".strip").scrollLeft = 0;
  });
  async function carga(){
    try {
      const r = await fetch("precios.json?" + Date.now(), {cache: "no-store"});
      if (!r.ok) throw 0;
      Q = await r.json(); box.hidden = false; pinta();
    } catch (e) {}
  }
  carga(); setInterval(carga, 60000);
})();
</script>"""


def vivo_html(rows, ok):
    """Panel con precios del día (lee precios.json en el navegador). rows: todas las filas de la página; ok: su ranking."""
    pos = {r["tk"]: i + 1 for i, r in enumerate(ok)}
    meta = [[r["tk"], pos.get(r["tk"]), round(r["_T"], 1), (round(r["_tend"], 4) if r.get("_tend") else None), 1 if r["_mv"] < 1e8 else 0,
             (round(min(x for x in (r["_tend"], (r.get("_tendx") or 0) * 1.05) if x), 4) if r.get("_tend") else None),
             (round(r["_tendx"], 4) if r.get("_tendx") else None), 1 if (r.get("_S") and es_buena(r)) else 0] for r in rows]
    tabs = [("cand", "Candidatas"), ("top", "Top ranking"), ("mia", "Mi cartera"), ("alzas", "Más suben"), ("bajas", "Más bajan"), ("mont", "Más transadas")]
    return ("<!--VIVO-->" + VIVO_CSS +
            f"<section id=\"vivo\" hidden data-meta='{esc(json.dumps(meta, ensure_ascii=False))}'>"
            '<div class="vh"><h2>Mercado en vivo</h2><div class="st"></div></div>'
            '<div class="tabs" role="tablist">' + "".join(f'<button role="tab" data-k="{k}" aria-selected="{"true" if k == "cand" else "false"}">{t}</button>' for k, t in tabs) + "</div>"
            '<div class="strip"></div>'
            "<small>Precios del día desde Yahoo Finance (pueden venir con ~15–30 min de retraso). "
            "“vs. recta” recalcula con el precio de este momento cuánto está sobre o bajo su recta de precio de 5 años; "
            "“Candidatas” aplica la misma regla y el mismo orden de compra del informe con ese precio. "
            "“Mi cartera” muestra tus acciones (pide la frase de esa pestaña; tus datos siguen cifrados).</small>"
            "</section>" + VIVO_JS + "<!--/VIVO-->")


def nav_html(active):
    a = lambda href, txt, k: f'<a href="{href}" class="{"on" if k == active else ""}">{txt}</a>'
    return '<!--NAV--><nav class="topnav">' + a("ipsa.html", "Solo IPSA", "ipsa") + a("index.html", "Bolsa de Santiago", "bolsa") + a("cartera.html", "Mi cartera", "cartera") + "</nav><!--/NAV-->"


def ahora_cl(iso):
    d = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    try:
        from zoneinfo import ZoneInfo
        return d.astimezone(ZoneInfo("America/Santiago"))
    except Exception:
        return d - datetime.timedelta(hours=3)


def fecha_es(iso, hora=False):
    d = ahora_cl(iso)
    return f"{d.day} de {MESES_L[d.month - 1]} de {d.year}" + (f" a las {d.hour}:{d.minute:02d}" if hora else "")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", required=True); ap.add_argument("--ipsa", required=True)
    ap.add_argument("--delta"); ap.add_argument("--full"); ap.add_argument("--universo")
    ap.add_argument("--out", required=True)
    ap.add_argument("--total", type=float, help="suma de control que devolvió delta.js (campo total)")
    ap.add_argument("--web", action="store_true", help="genera index.html/ipsa.html completos con informe y navegación")
    ap.add_argument("--verif", help="datos/verificados.json: datos confirmados con fuentes primarias (prioridad sobre Yahoo)")
    ap.add_argument("--fund", help="fund.json con utilidades, flujo de caja y dividendos pagados")
    ap.add_argument("--persp", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datos", "perspectivas.json"),
                    help="datos/perspectivas.json: nota 1-5 de las perspectivas del negocio, con razón y fuente")
    ap.add_argument("--hist", help="historial.json con el ranking de cada día (para comparar con el día hábil anterior)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    html = open(a.page, encoding="utf-8").read(); hip = open(a.ipsa, encoding="utf-8").read()
    prev_base = base_from_page(html)
    fund = json.load(open(a.fund)) if a.fund and os.path.exists(a.fund) else {}
    verif = json.load(open(a.verif)) if a.verif and os.path.exists(a.verif) else {}
    persp = json.load(open(a.persp, encoding="utf-8")) if a.persp and os.path.exists(a.persp) else {}
    prev_rows = aplicar_persp(compute({k: dict(v) for k, v in prev_base.items()}, fund, verif), persp)
    prev_ok = rank(prev_rows); prev_rank = {r["tk"]: r["_rk"] for r in prev_ok}
    sin = []
    if a.full:
        full = json.load(open(a.full)); uni = json.load(open(a.universo))
        base = base_from_full(full, uni); fecha = full["fecha"]
    else:
        delta = json.load(open(a.delta)); base = prev_base; fecha = delta["fecha"]
        if a.total is not None:
            def flat(x): return sum(flat(y) for y in x) if isinstance(x, list) else (x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0)
            tot = round(sum(flat(v) for v in delta["data"].values()))
            if abs(tot - a.total) > max(2, 1e-9 * abs(a.total)):
                sys.exit(f"ERROR: la suma de control no coincide ({tot} vs {a.total}). Revisa la copia de los datos.")
            print(f"Suma de control OK ({tot})", file=sys.stderr)
        sin = apply_delta(base, delta)
        uni_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "universo.json")
        if os.path.exists(uni_path):
            nuevas = agregar_nuevas(base, delta, json.load(open(uni_path, encoding="utf-8")))
            if nuevas: print("Acciones nuevas en el ranking:", ", ".join(nuevas), file=sys.stderr)
    now = ahora_cl(fecha)
    yrs = [now.year - 5 + i for i in range(5)]
    fixes(base, yrs)
    frescos = None if a.full else {tk for tk in base if tk not in sin}
    aplicar_verificados(base, verif, yrs, now.date(), frescos)
    rows = aplicar_persp(compute(base, fund, verif), persp); ok = rank(rows)
    hoy = now.strftime("%Y-%m-%d")
    hist = {}
    if a.hist and os.path.exists(a.hist):
        hist = json.load(open(a.hist))
        antes = sorted(d for d in hist if d < hoy)
        if antes: prev_rank = hist[antes[-1]]
    m0 = next(iter(base.values()))["m0"]
    liq = {tk: b["lq"] for tk, b in base.items()}
    debt = {tk: b["fd"] for tk, b in base.items() if b["fd"]}
    ftxt = fecha_es(fecha, hora=a.web)
    out_rows = [clean(r) for r in sorted(rows, key=lambda r: (r["_rk"] is None, r["_rk"] or 0, -r["_T"]))]
    ip_rows = [r for r in out_rows if r["ipsa"]]
    rep = informe(ok, prev_rank, fecha_es(fecha, hora=True), sin)
    if a.web:
        ok_ip = [r for r in ok if r["ipsa"]]
        prev_ip = {}
        for tk, p in sorted(prev_rank.items(), key=lambda x: x[1]):
            if prev_base.get(tk, {}).get("ipsa"): prev_ip[tk] = len(prev_ip) + 1
        b1 = informe_html(ok, prev_rank, ftxt, sin, "Informe del día — Bolsa de Santiago")
        b2 = informe_html(ok_ip, prev_ip, ftxt, sin, "Informe del día — IPSA")
        open(os.path.join(a.out, "index.html"), "w", encoding="utf-8").write(patch_page(html, out_rows, liq, debt, m0, yrs, ftxt, b1, nav_html("bolsa"), vivo_html(rows, ok)))
        open(os.path.join(a.out, "ipsa.html"), "w", encoding="utf-8").write(patch_page(hip, ip_rows, liq, debt, m0, yrs, ftxt, b2, nav_html("ipsa"), vivo_html([r for r in rows if r["ipsa"]], ok_ip)))
    else:
        open(os.path.join(a.out, "ranking-bolsa.html"), "w", encoding="utf-8").write(patch_page(html, out_rows, liq, debt, m0, yrs, ftxt))
        open(os.path.join(a.out, "ranking-ipsa.html"), "w", encoding="utf-8").write(patch_page(hip, ip_rows, liq, debt, m0, yrs, ftxt))
    open(os.path.join(a.out, "informe.md"), "w", encoding="utf-8").write(rep)
    res = [{"tk": r["tk"], "rk": r["_rk"], "T": round(r["_T"], 1), "S": [round(x, 1) for x in r["_S"]], "dev": round(r["_dev"], 3), "devx": round(r["_devx"], 3),
            "ip": bool(r["ipsa"]), "px": r["last"], "rc": round(r["_tend"], 4) if r.get("_tend") else None, "tx": round(r["_tendx"], 4) if r.get("_tendx") else None,
            "lq": 1 if r["_mv"] < 1e8 else 0, "yt": r["yt"], "fut": r.get("fut"), "sec": r["_sec2"], "po": r["po"]} for r in ok]  # ip/px/rc/tx/lq: para la recomendación personal de «Mi cartera»
    json.dump({"fecha": fecha, "ranking": res}, open(os.path.join(a.out, "resumen.json"), "w"), ensure_ascii=False)
    if a.hist:
        hist[hoy] = {r["tk"]: r["_rk"] for r in ok}
        for d in sorted(hist)[:-40]: del hist[d]
        json.dump(hist, open(a.hist, "w"), ensure_ascii=False, separators=(",", ":"))
    print(rep)


if __name__ == "__main__":
    main()
