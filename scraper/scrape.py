#!/usr/bin/env python3
"""Legge i calendari dal sito della federazione e salva data/partite.json.

Uso normale:   python scraper/scrape.py
Prova locale:  python scraper/scrape.py --prova tests/fixture_tabella.html
"""
import json
import pathlib
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

RADICE = pathlib.Path(__file__).resolve().parent.parent
SQUADRE = RADICE / "squadre.json"
DATI = RADICE / "data" / "partite.json"
NOMI = RADICE / "data" / "nomi_squadre.json"
CLASSIFICHE_FILE = RADICE / "data" / "classifiche.json"
DEBUG = RADICE / "debug"

SELETTORE = "table.rz-grid-table tbody tr"

JS_RIGHE = """
() => [...document.querySelectorAll('table.rz-grid-table tbody tr')].map(tr =>
  [...tr.querySelectorAll('td')].map(td =>
    [...td.querySelectorAll('div.rid-08')].map(d => d.textContent.trim())
      .concat(td.querySelector('div.rid-08') ? [] : [td.textContent.trim()].filter(Boolean))))
"""


JS_TESTI = """
() => [...document.querySelectorAll('table.rz-grid-table tbody tr')].map(tr =>
  [...tr.querySelectorAll('td')].map(td => td.textContent.replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim()))
"""


def leggi_risultato(testo, parziali=""):
    """Estrae i set vinti 'casa-ospite' (es. '3-0'). Se manca, li conta dai parziali ('25-20 18-25 ...').
    Restituisce '' se la partita non risulta giocata."""
    m = re.search(r"(?<!\d)(\d{1,2})\s*[-–:]?\s*(\d{1,2})(?!\d)", testo or "")
    if m and (int(m.group(1)) or int(m.group(2))):
        return f"{int(m.group(1))}-{int(m.group(2))}"
    sets = re.findall(r"(\d+)\s*[-–:/]\s*(\d+)", parziali or "")
    if sets:
        a = sum(int(x) > int(y) for x, y in sets)
        b = sum(int(y) > int(x) for x, y in sets)
        if a or b:
            return f"{a}-{b}"
    return ""


def norm(testo):
    t = unicodedata.normalize("NFD", (testo or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[.'’]", "", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def corrisponde(cercato, nome_in_tabella):
    """Vero se tutte le parole del nome cercato compaiono nel nome in tabella."""
    nc, nt = norm(cercato), norm(nome_in_tabella)
    if not nc:
        return False
    return set(nc.split()) <= set(nt.split()) or nc in nt or nc.replace(" ", "") in nt.replace(" ", "")


def risultato_riga(c, testo):
    ris = " ".join(c[3]) if len(c) > 3 else ""
    par = " ".join(c[4]) if len(c) > 4 else ""
    if testo and len(testo) > 4:
        ris, par = ris or testo[3], par or testo[4]
    return leggi_risultato(ris, par)


def righe_a_partite(righe, testi=None):
    partite = []
    for n, c in enumerate(righe):
        if len(c) < 6 or not c[1] or len(c[2]) < 2:
            continue
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", c[1][0])
        if not m:
            continue
        data = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
        ora = ""
        if len(c[1]) > 1:
            t = re.search(r"(\d{1,2})[.:](\d{2})\s*$", c[1][1])
            if t:
                ora = f"{int(t.group(1)):02d}:{t.group(2)}"
        partite.append({
            "gara": c[0][0] if c[0] else "",
            "risultato": risultato_riga(c, testi[n] if testi and n < len(testi) else None),
            "data": data,
            "ora": ora,
            "casa": c[2][0],
            "ospite": c[2][1],
            "campo": c[5][0] if len(c[5]) > 0 else "",
            "indirizzo": c[5][1] if len(c[5]) > 1 else "",
        })
    return partite


def partite_della_squadra(squadra, tutte):
    out = []
    for p in tutte:
        in_casa = corrisponde(squadra["nome"], p["casa"])
        in_ospite = corrisponde(squadra["nome"], p["ospite"])
        if not (in_casa or in_ospite):
            continue
        if in_casa and not in_ospite:
            ct, avv = "Casa", p["ospite"]
        elif in_ospite and not in_casa:
            ct, avv = "Trasferta", p["casa"]
        else:
            ct, avv = "", f"{p['casa']} - {p['ospite']}"
        ris = p.get("risultato", "")
        if ris and ct == "Trasferta":  # sempre dal punto di vista della nostra squadra
            ris = "-".join(reversed(ris.split("-")))
        out.append({
            "id": squadra["id"], "squadra": squadra.get("etichetta", squadra["nome"]), "serie": squadra["serie"],
            "gara": p["gara"], "risultato": ris, "data": p["data"], "ora": p["ora"],
            "casa_trasferta": ct, "avversario": avv,
            "campo": p["campo"], "indirizzo": p["indirizzo"],
        })
    return out


def salva_debug(page, nome):
    DEBUG.mkdir(exist_ok=True)
    try:
        (DEBUG / f"{nome}.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(DEBUG / f"{nome}.png"), full_page=True)
    except Exception as e:  # il debug non deve mai bloccare il resto
        print(f"  (debug non salvato: {e})")


JS_NOMI = """
() => [...document.querySelectorAll('table.rz-grid-table tbody tr')].map(tr => {
  const td = tr.querySelectorAll('td')[2];
  const d = td ? td.querySelector('div.fw-bold') : null;
  return d ? d.textContent.trim() : null;
})
"""
RIGHE_ELENCO = "table.rz-grid-table tbody tr"
INTESTAZIONE_GARA = 'span.rz-column-title[title="Gara"]'


class SquadraNonTrovata(RuntimeError):
    def __init__(self, messaggio, nomi):
        super().__init__(messaggio)
        self.nomi = nomi


def scegli_riga(nome, nomi):
    """Indice della riga dell'elenco che corrisponde al nome cercato (la piu precisa)."""
    candidati = [(i, n) for i, n in enumerate(nomi) if n and corrisponde(nome, n)]
    if not candidati:
        return None
    esatti = [c for c in candidati if norm(c[1]) == norm(nome)]
    if esatti:
        return esatti[0][0]
    return min(candidati, key=lambda c: len(norm(c[1]).split()))[0]


def leggi_tabella_partite(page):
    page.wait_for_selector(INTESTAZIONE_GARA, timeout=30000)
    page.wait_for_function(
        "() => document.querySelectorAll('table.rz-grid-table tbody tr div.rid-08').length > 0",
        timeout=30000)
    page.wait_for_timeout(1500)
    righe = page.evaluate(JS_RIGHE)
    partite = righe_a_partite(righe, page.evaluate(JS_TESTI))
    if not partite:
        raise RuntimeError(f"tabella trovata ma nessuna partita leggibile ({len(righe)} righe)")
    return partite


JS_CLASSIFICA = """
() => {
  const tab = [...document.querySelectorAll('table.rz-grid-table')].find(t => /Punti/.test(t.innerText) && /Quoz/.test(t.innerText));
  if (!tab) return null;
  const txt = el => el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
  const righe = [...tab.querySelectorAll('tbody tr')].map(tr => {
    const td = [...tr.querySelectorAll('td')];
    if (td.length < 11) return null;
    const v = i => txt(td[i]);
    return {squadra: txt(td[0].querySelector('.rid-09')) || v(0), societa: txt(td[0].querySelector('.rid-07')),
            punti: v(1), g: v(2), v: v(3), p: v(4), sv: v(5), sp: v(6), qs: v(7), pf: v(8), ps: v(9), qp: v(10),
            nostra: tr.classList.contains('row-highlight')};
  }).filter(Boolean);
  const m = document.body.innerText.match(/Classifica [^\\n]*Girone [A-Z0-9]+/i);
  const titolo = m ? m[0].trim() : '';
  return {titolo, righe};
}
"""
CLASSIFICHE = {}


def leggi_classifica(page, id_squadra):
    """Apre la scheda 'Classifica Gir. X' e legge la tabella. Non blocca mai il resto: in caso di errore resta vuota."""
    try:
        page.locator('li[role="tab"]').filter(has_text=re.compile("classifica", re.I)).first.click(timeout=8000)
        page.wait_for_selector("text=Quoz. pnt", timeout=15000)
        page.wait_for_timeout(500)
        cl = page.evaluate(JS_CLASSIFICA)
        if cl and cl["righe"]:
            CLASSIFICHE[id_squadra] = cl
            print(f"  classifica: {len(cl['righe'])} squadre")
        else:
            print("  classifica: tabella vuota")
    except Exception as e:
        print(f"  (classifica non letta: {str(e)[:100]})")


def leggi_squadra(ctx, url, squadra, nome_debug):
    """Apre l'elenco del campionato, clicca sulla squadra e legge la tabella delle partite.
    Restituisce (partite_del_girone, nomi_dell_elenco)."""
    ultimo_errore = None
    for tentativo in (1, 2):
        page = ctx.new_page()
        nomi = []
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_selector(RIGHE_ELENCO + " td div.fw-bold", timeout=45000)
            page.wait_for_timeout(1000)
            nomi = page.evaluate(JS_NOMI)
            elenco = [n for n in nomi if n]
            i = scegli_riga(squadra["nome"], nomi)
            if i is None:
                raise SquadraNonTrovata(f"squadra '{squadra['nome']}' non trovata nell'elenco del campionato", elenco)
            page.locator(RIGHE_ELENCO).nth(i).locator("td").nth(2).locator("div.fw-bold").click()
            esito = leggi_tabella_partite(page), elenco
            leggi_classifica(page, squadra["id"])
            if squadra.get("id") in ("arcus-17f", "garbagnate-1df"):
                salva_debug(page, f"{squadra['id']}-tabella")
            return esito
        except SquadraNonTrovata as e:
            print(f"  {e}")
            salva_debug(page, nome_debug)
            raise
        except Exception as e:
            ultimo_errore = e
            print(f"  tentativo {tentativo} fallito: {e}")
            if tentativo == 2:
                salva_debug(page, nome_debug)
                e.nomi = [n for n in nomi if n]
        finally:
            page.close()
        time.sleep(3)
    raise ultimo_errore


def prova(file_html):
    url = pathlib.Path(file_html).resolve().as_uri()
    squadre = json.loads(SQUADRE.read_text(encoding="utf-8"))
    sq = next(s for s in squadre if s["id"] == "arcus-17f")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        tutte, elenco = leggi_squadra(ctx, url, sq, "prova")
        browser.close()
    print(f"Squadre nell'elenco: {len(elenco)}; partite lette: {len(tutte)}")
    print("Partite di", sq["nome"], sq["serie"])
    for r in partite_della_squadra(sq, tutte):
        print(" ", r)



# ---------------------------------------------------------------------
#  PGS Milano (volley.pgsmilano.org): scelta di campionato, categoria e squadra
# ---------------------------------------------------------------------
PGS_URL = "https://volley.pgsmilano.org/calendari"
# la prima voce di ogni menu e un segnaposto vuoto e nascosto (display: none): va ignorata
SEL_LISTA = 'ul[role="listbox"] li[role="option"]:not([style*="display: none"])'

JS_TAB_PGS = """
() => {
  const t = [...document.querySelectorAll('table')].find(t =>
    [...t.querySelectorAll('th')].some(th => th.textContent.trim() === 'Gara'));
  if (!t) return null;
  const h = [...t.querySelectorAll('thead th')].map(th => th.textContent.trim().toLowerCase());
  const r = [...t.querySelectorAll('tbody tr')].map(tr =>
    [...tr.querySelectorAll('td')].map(td => td.textContent.replace(/\\u00a0/g, ' ').trim()));
  return {h, r};
}
"""


class ErrorePgs(RuntimeError):
    def __init__(self, messaggio, info):
        super().__init__(messaggio)
        self.info = info


def varianti_categoria(c):
    n = norm(c)
    v = [n]
    m = re.fullmatch(r"u\s*(\d+)", n)
    if m:
        k = m.group(1)
        v += [f"u{k}", f"u {k}", f"under {k}", f"under{k}"]
    return v


def contiene_parola(testo_norm, variante):
    return re.search(r"(^| )" + re.escape(variante), testo_norm) is not None


def menu(page, aria):
    return page.locator(f'div[role="combobox"][aria-labelledby="{aria}"]')


def leggi_opzioni(page, attesa=15000):
    page.wait_for_selector(SEL_LISTA, timeout=attesa)
    return [t.strip() for t in page.locator(SEL_LISTA).all_inner_texts()]


def chiudi_lista(page):
    """Chiude il menu aperto. Escape non sempre arriva al menu: se resta aperto clicca fuori."""
    for metodo in ("escape", "fuori"):
        if metodo == "escape":
            page.keyboard.press("Escape")
        else:
            page.mouse.click(3, 3)
        try:
            page.wait_for_selector('ul[role="listbox"]', state="detached", timeout=2500)
            return
        except Exception:
            pass


def clicca_opzione(page, i):
    page.locator(SEL_LISTA).nth(i).click()
    try:
        page.wait_for_selector('ul[role="listbox"]', state="detached", timeout=10000)
    except Exception:
        pass
    page.wait_for_timeout(800)


def apri_menu(page, aria):
    menu(page, aria).click()
    return leggi_opzioni(page)


def elenco_squadre(page):
    """Apre il campo Squadra e restituisce le opzioni (riprova se l'elenco non e ancora pronto)."""
    inp = page.locator("#available-teams")
    for _ in range(4):
        inp.click()
        try:
            return leggi_opzioni(page, attesa=6000)
        except Exception:
            chiudi_lista(page)
            page.wait_for_timeout(1500)
    return []


JS_DIALOGO = """
() => { const d = document.querySelector('[role="dialog"]'); return d ? d.innerText : ''; }
"""
SCARTA_DIALOGO = ("campo di gioco", "visualizza su google maps", "chiudi")


def chiudi_dialogo(page):
    try:
        page.get_by_role("button", name=re.compile("chiudi", re.I)).first.click(timeout=3000)
    except Exception:
        page.keyboard.press("Escape")
    try:
        page.wait_for_selector('[role="dialog"]', state="detached", timeout=4000)
    except Exception:
        pass


def spezza_luogo(testo):
    """'PALA ARLUNO - VIA ENRICO TOTI 2 - ARLUNO' -> ('PALA ARLUNO', 'ARLUNO - VIA ENRICO TOTI 2')"""
    parti = [x.strip() for x in testo.split(" - ") if x.strip()]
    if len(parti) >= 3:
        return parti[0], f"{parti[-1]} - {' - '.join(parti[1:-1])}"
    if len(parti) == 2:
        return parti[0], parti[1]
    return "", testo


def leggi_indirizzi(page, squadra, partite):
    """Nella tabella PGS il luogo e dietro un'icona a spillo: si clicca, si aspetta che nella finestra
    'Campo di gioco' compaia l'indirizzo, si legge e si chiude. Ogni esito e annotato in debug/."""
    primo = True
    log = []
    for p in partite:
        if not (corrisponde(squadra["nome"], p["casa"]) or corrisponde(squadra["nome"], p["ospite"])):
            continue
        esito = ""
        try:
            cella = page.locator("table tbody tr").nth(p["riga"]).locator("td").nth(p["col_ind"])
            icona = cella.locator("svg, button").first
            if icona.count() == 0:
                esito = "nessuna icona"
                continue
            icona.click(timeout=5000)
            page.wait_for_selector('[role="dialog"]', timeout=5000)
            righe, grezzo = [], ""
            for _ in range(16):  # fino a ~8 secondi: l'indirizzo puo arrivare dopo l'apertura
                grezzo = page.evaluate(JS_DIALOGO)
                righe = [l.strip() for l in grezzo.split("\n")
                         if l.strip() and l.strip().lower() not in SCARTA_DIALOGO]
                if righe:
                    break
                page.wait_for_timeout(500)
            if primo:
                salva_debug(page, f"{squadra['id']}-spillo")
                primo = False
            if righe:
                p["campo"], p["indirizzo"] = spezza_luogo(righe[0])
                esito = "ok"
            else:
                esito = f"finestra senza indirizzo: {grezzo!r}"
                salva_debug(page, f"{squadra['id']}-vuota-{p.get('gara')}")
        except Exception as e:
            esito = f"errore: {str(e)[:120]}"
        finally:
            log.append(f"{p.get('gara')} {p.get('data')}: {esito}")
            chiudi_dialogo(page)
    try:
        (DEBUG / f"{squadra['id']}-luoghi.txt").write_text("\n".join(log), encoding="utf-8")
    except Exception:
        pass


def pgs_righe(tab):
    h = tab["h"]

    def col(nome, default):
        return h.index(nome) if nome in h else default

    i_gara, i_data, i_ora = col("gara", 0), col("data", 2), col("ora", 3)
    i_ind, i_casa, i_osp = col("indirizzo", 4), col("squadra in casa", 5), col("squadra in trasferta", 6)
    i_ris = col("risultato", 7)
    partite = []
    for n_riga, c in enumerate(tab["r"]):
        if len(c) <= max(i_data, i_ora, i_casa, i_osp):
            continue
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", c[i_data])
        if not m:
            continue
        t = re.search(r"(\d{1,2})[.:](\d{2})", c[i_ora])
        partite.append({
            "gara": c[i_gara] if i_gara < len(c) else "",
            "risultato": leggi_risultato(c[i_ris]) if i_ris < len(c) else "",
            "data": f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}",
            "ora": f"{int(t.group(1)):02d}:{t.group(2)}" if t else "",
            "casa": c[i_casa], "ospite": c[i_osp],
            "campo": "",
            "indirizzo": c[i_ind] if i_ind < len(c) else "",
            "riga": n_riga, "col_ind": i_ind,
        })
    return partite


def pgs_una_volta(page, squadra, info, classifica=False):
    page.goto(PGS_URL, wait_until="domcontentloaded", timeout=60000)
    box = menu(page, "available-campionati")
    box.wait_for(timeout=45000)
    for _ in range(30):
        if norm(box.inner_text()):
            break
        page.wait_for_timeout(1000)

    # campionato (la stagione)
    voluto = norm(squadra["campionato"])
    if voluto not in norm(box.inner_text()):
        opz = apri_menu(page, "available-campionati")
        info["campionati"] = opz
        scelte = [i for i, t in enumerate(opz) if voluto in norm(t)]
        if not scelte:
            raise ErrorePgs(f"campionato '{squadra['campionato']}' non trovato", info)
        clicca_opzione(page, min(scelte, key=lambda i: len(opz[i])))
    else:
        info["campionati"] = [box.inner_text().strip()]

    # categoria: provo ogni categoria che somiglia a quella cercata, finche trovo la squadra
    opz_cat = apri_menu(page, "available-categorie")
    info["categorie"] = opz_cat
    var = varianti_categoria(squadra["categoria"])
    candidate = [i for i, t in enumerate(opz_cat) if any(contiene_parola(norm(t), v) for v in var)]
    if not candidate:
        chiudi_lista(page)
        raise ErrorePgs(f"categoria '{squadra['categoria']}' non trovata", info)
    for k, i in enumerate(candidate):
        if k > 0:  # il menu e gia aperto la prima volta; poi va riaperto
            apri_menu(page, "available-categorie")
        clicca_opzione(page, i)
        opz_sq = elenco_squadre(page)
        info.setdefault("squadre", {})[opz_cat[i]] = opz_sq
        j = scegli_riga(squadra["nome"], opz_sq)
        if j is None:
            chiudi_lista(page)
            continue
        clicca_opzione(page, j)
        if classifica:  # pagina /classifiche: legge la tabella del girone della squadra
            page.wait_for_selector("th >> text=Punti", timeout=30000)
            page.wait_for_timeout(500)
            cl = page.evaluate(JS_CLASSIFICA_PGS)
            if not cl or not cl["righe"]:
                raise ErrorePgs("tabella classifica PGS vuota", info)
            CLASSIFICHE[squadra["id"]] = cl
            print(f"  classifica PGS: {len(cl['righe'])} squadre")
            return []
        fine = time.time() + 30
        while time.time() < fine:
            tab = page.evaluate(JS_TAB_PGS)
            if tab:
                partite = pgs_righe(tab)
                if any(corrisponde(squadra["nome"], p["casa"]) or corrisponde(squadra["nome"], p["ospite"]) for p in partite):
                    leggi_indirizzi(page, squadra, partite)
                    return partite
            page.wait_for_timeout(1000)
        raise ErrorePgs("la tabella delle partite non e comparsa dopo la scelta della squadra", info)
    raise ErrorePgs(f"squadra '{squadra['nome']}' non trovata nelle categorie {[opz_cat[i] for i in candidate]}", info)


JS_CLASSIFICA_PGS = """
() => {
  const tab = [...document.querySelectorAll('table')].find(t => /Punti/.test(t.innerText) && /Quoziente/.test(t.innerText));
  if (!tab) return null;
  const txt = el => el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
  const righe = [...tab.querySelectorAll('tbody tr')].map(tr => {
    const td = [...tr.querySelectorAll('td')];
    if (td.length < 8) return null;
    const g = txt(td[2]), v = txt(td[3]);
    return {squadra: txt(td[0]), societa: td[0].querySelector('svg') ? 'fuori classifica' : '', punti: txt(td[1]), g, v,
            p: String(Math.max(0, (parseInt(g) || 0) - (parseInt(v) || 0))), sv: txt(td[4]), sp: txt(td[5]), qs: txt(td[6]), pf: '', ps: '',
            qp: txt(td[7]), pen: td[8] ? txt(td[8]) : '', nostra: !!td[0].querySelector('b')};
  }).filter(Boolean);
  const m = document.body.innerText.match(/Categoria [^\\n]*Girone [^\\n]*/);
  return {titolo: m ? m[0].trim() : '', righe};
}
"""


def sonda_pgs_classifica(ctx, squadra):
    """Stessa selezione dei calendari (campionato, categoria, squadra) ma nella pagina /classifiche."""
    global PGS_URL
    vecchio = PGS_URL
    page = ctx.new_page()
    try:
        PGS_URL = "https://volley.pgsmilano.org/classifiche"
        pgs_una_volta(page, squadra, {}, classifica=True)
    except Exception as e:
        print(f"  (sonda classifica PGS non riuscita: {str(e)[:120]})")
        salva_debug(page, f"{squadra['id']}-classifica-errore")
    finally:
        PGS_URL = vecchio
        page.close()


def leggi_pgs(ctx, squadra, nome_debug, url=None):
    global PGS_URL
    if url:
        PGS_URL = url
    info = {}
    ultimo = None
    for tentativo in (1, 2):
        page = ctx.new_page()
        try:
            return pgs_una_volta(page, squadra, info), info
        except Exception as e:
            ultimo = e
            print(f"  tentativo {tentativo} fallito: {e}")
            if tentativo == 2:
                salva_debug(page, nome_debug)
        finally:
            page.close()
        time.sleep(3)
    if not isinstance(ultimo, ErrorePgs):
        ultimo = ErrorePgs(str(ultimo), info)
    raise ultimo


def prova_pgs(file_html, id_squadra):
    url = pathlib.Path(file_html).resolve().as_uri()
    squadre = json.loads(SQUADRE.read_text(encoding="utf-8"))
    sq = next(s for s in squadre if s["id"] == id_squadra)
    sq = {**sq, "nome": sq.get("cerca", sq["nome"]), "etichetta": sq["nome"]}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        tutte, info = leggi_pgs(ctx, sq, "prova-pgs", url=url)
        browser.close()
    print(f"Partite lette: {len(tutte)}; categorie viste: {info.get('categorie')}")
    for r in partite_della_squadra(sq, tutte):
        print(" ", r)



# ---------------------------------------------------------------------
#  Calendari regionali FIPAV Lombardia (matchshare.it): una pagina per girone
# ---------------------------------------------------------------------
JS_MATCHSHARE = """
() => [...document.querySelectorAll('tr.match[data-mid]')].map(tr => ({
  gara: tr.dataset.numero || '',
  giorno: tr.dataset.giorno || '',
  ora: tr.dataset.ora || '',
  squadre: [...tr.querySelectorAll('span.squadra')].map(s => s.textContent.replace(/\\s+/g, ' ').trim()),
  luogo: ((tr.querySelector('td.placetd') || {}).textContent || '').replace(/\\s+/g, ' ').trim()
}))
"""


def matchshare_a_partite(righe):
    partite = []
    for r in righe:
        if len(r.get("squadre", [])) < 2:
            continue
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", r.get("giorno", ""))
        if not m:
            continue
        t = re.match(r"(\d{1,2}):(\d{2})", r.get("ora", ""))
        partite.append({
            "gara": r.get("gara", ""),
            "data": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
            "ora": f"{int(t.group(1)):02d}:{t.group(2)}" if t else "",
            "casa": r["squadre"][0], "ospite": r["squadre"][1],
            "campo": r.get("luogo", ""), "indirizzo": "",
        })
    return partite


def leggi_matchshare(ctx, url, nome_debug):
    """Apre la pagina del girone e legge tutte le partite (la pagina contiene tutte le giornate).
    Restituisce (partite, nomi_delle_squadre)."""
    ultimo = None
    for tentativo in (1, 2):
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_selector("tr.match[data-mid]", state="attached", timeout=45000)
            partite = matchshare_a_partite(page.evaluate(JS_MATCHSHARE))
            if not partite:
                raise RuntimeError("pagina trovata ma nessuna partita leggibile")
            nomi = sorted({n for q in partite for n in (q["casa"], q["ospite"])})
            return partite, nomi
        except Exception as e:
            ultimo = e
            print(f"  tentativo {tentativo} fallito: {e}")
            if tentativo == 2:
                salva_debug(page, nome_debug)
        finally:
            page.close()
        time.sleep(3)
    raise ultimo


def prova_matchshare(file_html, id_squadra):
    url = pathlib.Path(file_html).resolve().as_uri()
    squadre = json.loads(SQUADRE.read_text(encoding="utf-8"))
    sq = next(s for s in squadre if s["id"] == id_squadra)
    sq = {**sq, "nome": sq.get("cerca", sq["nome"]), "etichetta": sq["nome"]}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        tutte, nomi = leggi_matchshare(ctx, url, "prova-ms")
        browser.close()
    mie = partite_della_squadra(sq, tutte)
    print(f"Partite nel girone: {len(tutte)}; squadre: {len(nomi)}; della squadra: {len(mie)}")
    for r in mie[:4]:
        print(" ", r)


def unisci_info(tot, info):
    for k in ("campionati", "categorie"):
        for v in info.get(k, []):
            if v not in tot[k]:
                tot[k].append(v)
    tot["squadre"].update(info.get("squadre", {}))


COMUNICATI = RADICE / "data" / "comunicati"


def applica_comunicati(s, trovate):
    """Classifica e risultati dai Comunicati Ufficiali (PDF caricati a mano in data/comunicati/)."""
    import comunicati as cu
    try:
        classifica, risultati, usato, calendario = cu.leggi_cartella(s["campionato"], COMUNICATI)
    except Exception as e:
        print(f"  comunicati: errore {e}")
        return trovate
    nostra = s.get("cerca", s["nome"])
    if classifica:
        CLASSIFICHE[s["id"]] = cu.in_formato_app(classifica, nostra, s["campionato"])
        print(f"  comunicati: classifica da {usato[0]} (CU {usato[1][3]} del {usato[1][2]:02d}/{usato[1][1]:02d})")
    if calendario:
        base = {"id": s["id"], "squadra": s["etichetta"], "serie": s["serie"]}
        trovate, mod, nuove = cu.aggiorna_partite(trovate, calendario, nostra, base)
        print(f"  comunicati: calendario, {mod} gare aggiornate, {nuove} nuove")
    n = 0
    for p in trovate:
        r = risultati.get(str(p.get("gara")))
        ris = cu.risultato_per(r, nostra) if r else None
        if ris:
            p["risultato"], p["parziali"] = ris, r["parziali"]
            n += 1
    print(f"  comunicati: {n} risultati")
    return trovate


def main():
    squadre = json.loads(SQUADRE.read_text(encoding="utf-8"))
    vecchio = json.loads(DATI.read_text(encoding="utf-8")) if DATI.exists() else {}
    vecchie_partite = vecchio.get("partite", [])

    DEBUG.mkdir(exist_ok=True)
    for f in DEBUG.glob("*"):
        if f.name != ".gitkeep":
            f.unlink()

    partite, problemi, nomi, falliti = [], [], {}, 0
    pgs_info = {"campionati": [], "categorie": [], "squadre": {}}
    for i, s0 in enumerate(squadre):
        # "nome" e quello mostrato nell'app; "cerca" (se c'e) e il nome usato sul sito
        s = {**s0, "nome": s0.get("cerca", s0["nome"]), "etichetta": s0["nome"]}
        codice = s["url"].rstrip("/").split("/")[-2]
        etichetta = f"{s0['nome']} {s0['serie']}"
        print(f"Leggo {etichetta}: {s['url']}")
        try:
            if s.get("fonte") == "manuale":
                # calendario inserito a mano (sito non raggiungibile da GitHub)
                f = RADICE / "data" / "manuale" / f"{s['id']}.json"
                trovate = [{"id": s["id"], "squadra": s["etichetta"], "serie": s["serie"], **p}
                           for p in json.loads(f.read_text(encoding="utf-8"))]
                print(f"  manuale: {len(trovate)} partite")
                if s.get("campionato") and list(COMUNICATI.glob("*.pdf")):
                    trovate = applica_comunicati(s, trovate)
                partite += trovate
                continue
            if s.get("fonte") == "matchshare":
                tutte, elenco = leggi_matchshare(RUNTIME["ctx"], s["url"], s["id"])
                nomi[s["id"]] = elenco
            elif s.get("fonte") == "pgs":
                tutte, info = leggi_pgs(RUNTIME["ctx"], s, s["id"], url=s["url"])
                unisci_info(pgs_info, info)
                sonda_pgs_classifica(RUNTIME["ctx"], s)
            else:
                tutte, elenco = leggi_squadra(RUNTIME["ctx"], s["url"], s, f"{s['id']}")
                nomi[codice] = elenco
            trovate = partite_della_squadra(s, tutte)
            print(f"  ok: {len(tutte)} partite nel girone, {len(trovate)} della squadra")
            if not trovate:
                problemi.append({"squadra": etichetta, "messaggio": "nessuna partita trovata nella tabella"})
            partite += trovate
        except Exception as e:
            falliti += 1
            if getattr(e, "nomi", None):
                nomi[codice] = e.nomi
            if getattr(e, "info", None):
                unisci_info(pgs_info, e.info)
            print(f"  ERRORE: {e}")
            problemi.append({"squadra": etichetta, "messaggio": str(e)[:160]})
            partite += [p for p in vecchie_partite if p.get("id") == s["id"]]
        if i < len(squadre) - 1:
            time.sleep(2)

    # classifiche: quelle non lette questa volta restano quelle dell'ultima lettura
    vecchie_cl = json.loads(CLASSIFICHE_FILE.read_text(encoding="utf-8")).get("squadre", {}) if CLASSIFICHE_FILE.exists() else {}
    cl_finali = {s["id"]: CLASSIFICHE.get(s["id"]) or vecchie_cl.get(s["id"]) for s in squadre}
    CLASSIFICHE_FILE.write_text(json.dumps({
        "aggiornato": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "squadre": {k: v for k, v in cl_finali.items() if v},
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    partite.sort(key=lambda p: (p["data"], p["ora"], p["squadra"]))
    DATI.parent.mkdir(exist_ok=True)
    DATI.write_text(json.dumps({
        "aggiornato": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "problemi": problemi,
        "squadre": [{k: s[k] for k in ("id", "nome", "serie", "url", "nascosta") if k in s} for s in squadre],
        "partite": partite,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    if pgs_info["categorie"] or pgs_info["squadre"]:
        nomi["pgs"] = pgs_info
    if nomi:
        NOMI.write_text(json.dumps(nomi, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"Salvate {len(partite)} partite. Problemi: {len(problemi)}")
    if squadre and falliti == len(squadre):
        sys.exit(1)


RUNTIME = {}


def avvia():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        RUNTIME["ctx"] = browser.new_context(locale="it-IT", timezone_id="Europe/Rome")
        try:
            main()
        finally:
            browser.close()


if __name__ == "__main__":
    if len(sys.argv) > 3 and sys.argv[1] == "--prova-ms":
        prova_matchshare(sys.argv[2], sys.argv[3])
    elif len(sys.argv) > 3 and sys.argv[1] == "--prova-pgs":
        prova_pgs(sys.argv[2], sys.argv[3])
    elif len(sys.argv) > 2 and sys.argv[1] == "--prova":
        prova(sys.argv[2])
    else:
        avvia()
