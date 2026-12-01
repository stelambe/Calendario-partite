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
    classifica, risultati, usato = [], {}, None
    for n, nome, t in letti:
        c, r = leggi_testo(t, girone)
        risultati.update(r)
        if c:
            classifica, usato = c, (nome, n)
    return classifica, risultati, usato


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
