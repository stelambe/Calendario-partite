"""Legge i Comunicati Ufficiali FIPAV Lombardia (PDF) messi in data/comunicati/.

I PDF stanno su matchshare, che vieta lo scraping: non vengono scaricati dal
programma, li carica a mano l'utente. Qui si estraggono solo classifica e
risultati del girone richiesto.
"""
import re
import shutil
import subprocess
from pathlib import Path

CARTELLA = Path(__file__).resolve().parent.parent / "data" / "comunicati"

RE_CU = re.compile(r"COMUNICATO\s+n\.\s*(\d+)\s+del\s+(\d\d)/(\d\d)/(\d{4})")
RE_TESTA = re.compile(r"^(Pos\.|Gara|N)\s+(Serie\s.+?Girone\s+\w+)(?:\s|$)")
RE_CLASS = re.compile(
    r"^(\d+)\s+(.+?)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)\s+(\d+)\s+(\d+)\s+([\d.]+)\s*$")
RE_SOLO_GIRONE = re.compile(r"^\s*(Serie\s.+?Girone\s+\w+)\s*$")
RE_CAL = re.compile(r"^(\d+)\s+(\d\d)-(\d\d)-(\d{4})\s+(\d\d:\d\d)\s+(.+?)\s{2,}(.+?)\s*$")
RE_RIS = re.compile(
    r"^(\d+)\s+(\d\d)-(\d\d)-(\d{4})\s+(\d\d:\d\d)\s+(.+?)\s{2,}(\d)-(\d)\s+(\d.*)$")


def testo_pdf(pdf):
    if not shutil.which("pdftotext"):
        raise RuntimeError("pdftotext non trovato")
    return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], check=True,
                          capture_output=True, text=True).stdout


def numero_cu(testo):
    m = RE_CU.search(testo)
    if not m:
        return None
    return (int(m.group(4)), int(m.group(3)), int(m.group(2)), int(m.group(1)))  # ordinabile


def virgola(x):
    return x.replace(".", ",")


def leggi_testo(testo, girone):
    """-> (classifica[list di dict], risultati[dict gara -> (casa, ospite, gc, go, parziali)])"""
    g = girone.lower()
    classifica, grezzi = [], []
    contesto = None
    for riga in testo.splitlines():
        t = RE_TESTA.match(riga)
        if t:
            contesto = (t.group(1), t.group(2).strip().lower())
            continue
        if not contesto or contesto[1] != g:
            continue
        if contesto[0] == "Pos.":
            m = RE_CLASS.match(riga.strip())
            if m:
                classifica.append(m.groups())
        elif contesto[0] == "Gara":
            m = RE_RIS.match(riga.strip())
            if m:
                grezzi.append(m.groups())
    nomi = [c[1].strip() for c in classifica]
    risultati = {}
    for gara, gg, mm, aa, ora, squadre, sc, so, parz in grezzi:
        casa = osp = None
        for nome in nomi:  # i nomi possono contenere " - ": si divide usando quelli della classifica
            if squadre.startswith(nome + " - ") and squadre[len(nome) + 3:].strip() in nomi:
                casa, osp = nome, squadre[len(nome) + 3:].strip()
                break
        if casa:
            risultati[gara] = {"casa": casa, "ospite": osp, "sc": int(sc), "so": int(so),
                               "parziali": parz.strip(), "data": f"{aa}-{mm}-{gg}", "ora": ora}
    return classifica, risultati


def dividi_squadre(txt, nomi):
    """'A - B' dove i nomi possono contenere ' - ': si usano i nomi della classifica."""
    for nome in nomi:
        if txt.startswith(nome + " - ") and txt[len(nome) + 3:].strip() in nomi:
            return nome, txt[len(nome) + 3:].strip()
    return None, None


def leggi_calendario(testo, girone, nomi):
    """Gare del girone dalle sezioni CALENDARI (campo prima delle squadre) e
    PROSSIMO TURNO (squadre prima del campo). -> dict gara -> dati, prossimo turno per ultimo."""
    g = girone.lower()
    cal, prossimo = {}, {}
    contesto = None
    for riga in testo.splitlines():
        t = RE_TESTA.match(riga)
        if t:
            contesto = (t.group(1), t.group(2).strip().lower())
            continue
        a = RE_SOLO_GIRONE.match(riga)
        if a:
            contesto = ("CAL", a.group(1).strip().lower())
            continue
        if not contesto or contesto[1] != g or contesto[0] not in ("CAL", "N"):
            continue
        m = RE_CAL.match(riga.strip())
        if not m:
            continue
        gara, gg, mm, aa, ora, x, y = m.groups()
        if contesto[0] == "CAL":
            campo, sq = x, y
        else:
            sq, campo = x, y
        casa, osp = dividi_squadre(sq.strip(), nomi)
        if not casa:
            continue
        (cal if contesto[0] == "CAL" else prossimo)[gara] = {
            "casa": casa, "ospite": osp, "campo": campo.strip(),
            "data": f"{aa}-{mm}-{gg}", "ora": ora}
    cal.update(prossimo)
    return cal


def leggi_cartella(girone, cartella=CARTELLA):
    """Unisce tutti i PDF: la classifica e quella del CU piu recente, i risultati si sommano."""
    pdfs = sorted(Path(cartella).glob("*.pdf"))
    letti = []
    for p in pdfs:
        try:
            t = testo_pdf(p)
        except Exception as e:
            print(f"  comunicati: {p.name} non letto ({e})")
            continue
        n = numero_cu(t)
        if n:
            letti.append((n, p.name, t))
    letti.sort(key=lambda x: x[0])
    classifica, risultati, usato, calendario = [], {}, None, {}
    for n, nome, t in letti:
        c, r = leggi_testo(t, girone)
        risultati.update(r)
        if c:
            classifica, usato = c, (nome, n)
            calendario.update(leggi_calendario(t, girone, [x[1].strip() for x in c]))
    return classifica, risultati, usato, calendario


def in_formato_app(classifica, nostra, girone):
    righe = []
    for pos, sq, p, g, v, sv, sp, qs, pf, ps, qp in classifica:
        sq = sq.strip()
        righe.append({"squadra": sq.title(), "societa": "", "punti": p, "g": g, "v": v,
                      "p": str(int(g) - int(v)), "sv": sv, "sp": sp, "qs": virgola(qs),
                      "pf": pf, "ps": ps, "qp": virgola(qp),
                      "nostra": nostra.lower() in sq.lower()})
    return {"titolo": f"Classifica {girone}", "righe": righe}


def risultato_per(r, nostra):
    """Risultato dal punto di vista della nostra squadra."""
    if nostra.lower() in r["casa"].lower():
        return f"{r['sc']}-{r['so']}"
    if nostra.lower() in r["ospite"].lower():
        return f"{r['so']}-{r['sc']}"
    return None


def norm_campo(x):
    return re.sub(r"[^A-Z0-9]", "", x.upper())


def stesso_campo(a, b):
    """I campi nei comunicati sono troncati (36 caratteri): bastano gli inizi uguali."""
    a, b = norm_campo(a), norm_campo(b)
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def aggiorna_partite(trovate, calendario, nostra, base):
    """Applica il calendario dei comunicati alle partite della squadra.
    Gare gia presenti: si aggiornano data, ora e (solo se cambia davvero) campo.
    Gare nuove: si aggiungono. -> (partite, aggiornate, aggiunte)"""
    indirizzi = {norm_campo(p.get("campo", "")): p.get("indirizzo", "") for p in trovate}
    per_gara = {str(p["gara"]): p for p in trovate}
    mod = nuove = 0
    for gara, c in calendario.items():
        casa_nostra = nostra.lower() in c["casa"].lower()
        if not casa_nostra and nostra.lower() not in c["ospite"].lower():
            continue
        p = per_gara.get(gara)
        if p:
            cambia = False
            for k in ("data", "ora"):
                if p.get(k) != c[k]:
                    p[k], cambia = c[k], True
            if not stesso_campo(p.get("campo", ""), c["campo"]):
                p["campo"] = c["campo"]
                p["indirizzo"] = indirizzi.get(norm_campo(c["campo"]), "")
                cambia = True
            mod += cambia
        else:
            nuova = {**base, "gara": gara, "data": c["data"], "ora": c["ora"],
                     "casa_trasferta": "Casa" if casa_nostra else "Trasferta",
                     "avversario": c["ospite"] if casa_nostra else c["casa"],
                     "campo": c["campo"], "indirizzo": indirizzi.get(norm_campo(c["campo"]), "")}
            trovate.append(nuova)
            nuove += 1
    return trovate, mod, nuove
