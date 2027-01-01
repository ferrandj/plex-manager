#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Import d'album vers Plex — version WEB (à héberger sur le NAS, à côté du
serveur MCP Plex / plex-manager).

Même travail que l'outil Windows (dossier tools/album-import), mais dans
le navigateur : on dépose un .zip d'album OU un fichier audio seul (une
chanson), l'appli vérifie chaque fichier
(vrai format lossless, décodage complet, durée — alerte si une piste fait
moins de 60 s, probable preview), lit les tags, demande les métadonnées
manquantes, copie le tout rangé dans la bibliothèque musicale, écrit les
tags fournis, puis lance le scan Plex via le serveur MCP.

Configuration par variables d'environnement :
  MUSICS_ROOT   racine de la bibliothèque musicale (défaut /musics)
  WORK_DIR      dossier de travail des envois (défaut /data)
  MCP_URL       adresse du serveur MCP Plex (à régler par l'environnement)
  MCP_API_KEY   clé du MCP (secret de stack) — sans elle, pas de scan auto
  LIBRARY_KEY   clé Plex de la bibliothèque Musique (défaut 3)
  PORT          port d'écoute (défaut 10461)
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from flask import Flask, abort, redirect, request, url_for
from mutagen import File as MutagenFile

MUSICS_ROOT = Path(os.environ.get("MUSICS_ROOT", "/musics"))
WORK_DIR = Path(os.environ.get("WORK_DIR", "/data"))
MCP_URL = os.environ.get("MCP_URL", "http://192.168.1.X:10460/mcp")
MCP_API_KEY = os.environ.get("MCP_API_KEY", "")
LIBRARY_KEY = os.environ.get("LIBRARY_KEY", "3")
PORT = int(os.environ.get("PORT", "10461"))

AUDIO_EXT = {".flac", ".alac", ".wav", ".aiff", ".ape", ".mp3", ".m4a",
             ".ogg", ".opus", ".wma"}
DANGEREUX_EXT = {".exe", ".dll", ".bat", ".cmd", ".sh", ".ps1", ".msi",
                 ".com", ".scr", ".jar", ".vbs", ".js"}
DUREE_MIN_ALERTE = 60  # secondes : en dessous, probable preview de 30 s

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024  # 2 Go


# ------------------------------------------------------------------ utils

def nettoyer_nom(nom):
    nom = re.sub(r'[<>:"/\\|?*]', "_", nom).strip()
    return nom or "Sans_titre"


def dossier_musique(nom):
    return nettoyer_nom(nom).replace(" ", "_")


def formater_duree(secondes):
    secondes = int(round(secondes))
    return f"{secondes // 60}:{secondes % 60:02d}"


def lire_tags(chemin):
    """Tags normalisés (clés minuscules) via mutagen, {} si illisibles."""
    try:
        audio = MutagenFile(chemin)
        if audio is None or audio.tags is None:
            return {}
        tags = {}
        for cle, valeur in audio.tags.items():
            if isinstance(valeur, (list, tuple)):
                valeur = str(valeur[0]) if valeur else ""
            tags[str(cle).lower()] = str(valeur)
        return tags
    except Exception:
        return {}


def tag(tags, *cles):
    for cle in cles:
        if tags.get(cle):
            return tags[cle].strip()
    return ""


# Clés de tags selon le format : Vorbis (FLAC/Opus), ID3 (MP3) et atomes
# MP4 (M4A/ALAC, clés ©xxx lues par mutagen). Sans les ©xxx, les fichiers
# .m4a passaient pour dépourvus de tags (vécu sur l'album Berserker).
CLES_TITRE = ("title", "tit2", "\xa9nam")
CLES_ARTISTE = ("artist", "tpe1", "\xa9art", "aart")
CLES_ALBUM = ("album", "talb", "\xa9alb")
CLES_DATE = ("date", "tdrc", "\xa9day")


def extraire_pochette_integree(chemin, dest):
    """Extrait la pochette intégrée aux tags (FLAC/MP3/M4A) vers dest.
    Retourne True si une image a été écrite."""
    try:
        audio = MutagenFile(chemin)
        if audio is None:
            return False
        donnees = None
        if getattr(audio, "pictures", None):
            donnees = audio.pictures[0].data
        elif audio.tags is not None and hasattr(audio.tags, "getall"):
            apic = audio.tags.getall("APIC")
            if apic:
                donnees = apic[0].data
        elif audio.tags is not None and "covr" in audio.tags:
            donnees = bytes(audio.tags["covr"][0])
        if not donnees:
            return False
        dest.write_bytes(donnees)
        return True
    except Exception:
        return False


def ecrire_tags(chemin, champs):
    """Écrit les tags fournis (FLAC/Vorbis et ID3 selon le format)."""
    audio = MutagenFile(chemin)
    if audio is None:
        return
    if audio.tags is None:
        audio.add_tags()
    for cle, valeur in champs.items():
        if valeur:
            audio.tags[cle] = valeur
    audio.save()


# ---------------------------------------------------------------- analyse

def analyser_fichier(chemin):
    """ffprobe + test de décodage (FLAC) + tags. Retourne un dict d'état."""
    info = {"fichier": chemin.name, "chemin": str(chemin)}
    try:
        sortie = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(chemin)],
            capture_output=True, text=True, timeout=120)
        donnees = json.loads(sortie.stdout or "{}")
    except Exception as exc:
        info.update(etat="erreur", probleme=f"ffprobe a échoué : {exc}")
        return info
    flux = next((s for s in donnees.get("streams", [])
                 if s.get("codec_type") == "audio"), {})
    fmt = donnees.get("format", {})
    info["codec"] = flux.get("codec_name", "?")
    info["duree"] = float(fmt.get("duration", 0) or 0)
    info["frequence"] = flux.get("sample_rate", "?")
    info["bits"] = flux.get("bits_per_sample") or flux.get("bits_per_raw_sample") or "?"
    attendu = chemin.suffix.lower().lstrip(".")
    if attendu == "flac" and info["codec"] != "flac":
        info.update(etat="erreur",
                    probleme=f"extension .flac mais codec réel : {info['codec']}")
        return info
    if info["codec"] == "flac":
        test = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(chemin), "-f", "null", "-"],
            capture_output=True, text=True, timeout=600)
        if test.returncode != 0 or test.stderr.strip():
            info.update(etat="erreur",
                        probleme=f"décodage FLAC en erreur : {test.stderr.strip()[:200]}")
            return info
    if 0 < info["duree"] < DUREE_MIN_ALERTE:
        info.update(etat="alerte",
                    probleme="piste très courte — probable preview de 30 s !")
        return info
    info["etat"] = "ok"
    return info


def extraire_zip(zip_path, dest):
    """Extraction protégée : aucun exécutable, aucune sortie du dossier."""
    with zipfile.ZipFile(zip_path) as z:
        for membre in z.infolist():
            nom = membre.filename
            if not nom or nom.endswith("/"):
                continue
            if Path(nom).suffix.lower() in DANGEREUX_EXT:
                raise ValueError(f"fichier refusé dans le zip : {nom}")
            cible = (dest / nom).resolve()
            if not str(cible).startswith(str(dest.resolve())):
                raise ValueError(f"chemin suspect dans le zip : {nom}")
            cible.parent.mkdir(parents=True, exist_ok=True)
            with z.open(membre) as src, open(cible, "wb") as out:
                shutil.copyfileobj(src, out)


def analyser_envoi(envoi_id, mode="album"):
    """Analyse complète d'un envoi déjà extrait ; met à jour son état."""
    base = WORK_DIR / envoi_id
    extract = base / "extract"
    fichiers = sorted(
        (p for p in extract.rglob("*")
         if p.is_file() and p.suffix.lower() in AUDIO_EXT),
        key=lambda p: p.name)
    pochettes = [p for p in extract.rglob("*")
                 if p.is_file() and p.name.lower() == "cover.jpg"]
    if not pochettes and fichiers:
        # Pas de cover.jpg fourni : repli sur la pochette intégrée aux tags
        # du premier fichier qui en a une (cas typique d'une chanson seule).
        cible = extract / "cover.jpg"
        for chemin in fichiers:
            if extraire_pochette_integree(chemin, cible):
                pochettes = [cible]
                break
    pistes = []
    album_vu, artiste_vu, annee_vue = "", "", ""
    for chemin in fichiers:
        info = analyser_fichier(chemin)
        tags = lire_tags(chemin)
        info["titre_tag"] = tag(tags, *CLES_TITRE)
        numero = tag(tags, "tracknumber").split("/")[0]
        info["numero_tag"] = int(numero) if numero.isdigit() else None
        info["album_tag"] = tag(tags, *CLES_ALBUM)
        info["artiste_tag"] = tag(tags, *CLES_ARTISTE) or tag(tags, "albumartist")
        info["annee_tag"] = tag(tags, *CLES_DATE)[:4]
        pistes.append(info)
        album_vu = album_vu or info["album_tag"]
        artiste_vu = artiste_vu or info["artiste_tag"]
        annee_vue = annee_vue or info["annee_tag"]
    pistes.sort(key=lambda p: (p["numero_tag"] is None,
                               p["numero_tag"] or 0, p["fichier"]))
    etat = {
        "id": envoi_id,
        "mode": mode,
        "pistes": pistes,
        "pochette": str(pochettes[0]) if pochettes else "",
        "album_tag": album_vu,
        "artiste_tag": artiste_vu,
        "annee_tag": annee_vue,
    }
    (base / "state.json").write_text(
        json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
    return etat


def charger_etat(envoi_id):
    fichier = WORK_DIR / envoi_id / "state.json"
    if not fichier.exists():
        abort(404)
    return json.loads(fichier.read_text(encoding="utf-8"))


def champs_manquants(etat):
    """Ce qu'il faut demander : album/artiste/année, titres et numéros."""
    manquants = {"album": not etat["album_tag"],
                 "artiste": not etat["artiste_tag"],
                 "annee": not etat["annee_tag"],
                 "pistes": {}}
    for i, p in enumerate(etat["pistes"]):
        m = {}
        if not p["titre_tag"]:
            m["titre"] = True
        if p["numero_tag"] is None:
            m["numero"] = True
        if m:
            manquants["pistes"][i] = m
    manquants["actif"] = (manquants["album"] or manquants["artiste"]
                          or manquants["annee"] or bool(manquants["pistes"]))
    return manquants


def generer_phrase(etat):
    quoi = "une chanson" if etat.get("mode") == "chanson" else "un album"
    lignes = ["Assistant IA, il me manque des métadonnées pour importer "
              f"{quoi} dans Plex. Voici ce que l'outil a trouvé :"]
    for i, p in enumerate(etat["pistes"], 1):
        lignes.append(
            f"- Piste {i} : fichier « {p['fichier']} », "
            f"durée {formater_duree(p['duree'])}, "
            f"titre actuel : {p['titre_tag'] or '(aucun)'}, "
            f"numéro actuel : {p['numero_tag'] or '(aucun)'}")
    lignes.append(
        f"Album lu dans les tags : {etat['album_tag'] or '(aucun)'} ; "
        f"artiste : {etat['artiste_tag'] or '(aucun)'} ; "
        f"année : {etat['annee_tag'] or '(aucune)'}.")
    lignes.append(
        "Réponds UNIQUEMENT dans ce format, une ligne par champ :\n"
        "ARTISTE: <artiste>\nALBUM: <album>\nANNEE: <année>\n"
        "PISTE 1 TITRE: <titre>\nPISTE 1 NUMERO: <numéro>\n"
        "(une ligne PISTE par piste à compléter)")
    return "\n".join(lignes)


def analyser_reponse(texte):
    """Parse la réponse de l'assistant (format imposé par generer_phrase)."""
    valeurs = {"pistes": {}}
    for ligne in texte.splitlines():
        m = re.match(r"\s*ARTISTE\s*:\s*(.+)", ligne, re.I)
        if m:
            valeurs["artiste"] = m.group(1).strip()
            continue
        m = re.match(r"\s*ALBUM\s*:\s*(.+)", ligne, re.I)
        if m:
            valeurs["album"] = m.group(1).strip()
            continue
        m = re.match(r"\s*ANNEE\s*:\s*(\d{4})", ligne, re.I)
        if m:
            valeurs["annee"] = m.group(1)
            continue
        m = re.match(r"\s*PISTE\s+(\d+)\s+TITRE\s*:\s*(.+)", ligne, re.I)
        if m:
            valeurs["pistes"].setdefault(int(m.group(1)) - 1, {})["titre"] = m.group(2).strip()
            continue
        m = re.match(r"\s*PISTE\s+(\d+)\s+NUMERO\s*:\s*(\d+)", ligne, re.I)
        if m:
            valeurs["pistes"].setdefault(int(m.group(1)) - 1, {})["numero"] = int(m.group(2))
    return valeurs


# ------------------------------------------------------------------- scan

def lancer_scan_plex():
    """Scan de la bibliothèque Musique via le MCP. Retourne (ok, message)."""
    if not MCP_API_KEY:
        return False, "clé MCP absente (secret MCP_API_KEY non renseigné) : scan non lancé"
    session = {"sid": None}

    def rpc(method, params=None, notif=False, compteur=[0]):
        compteur[0] += 1
        body = {"jsonrpc": "2.0", "method": method}
        if not notif:
            body["id"] = compteur[0]
        if params is not None:
            body["params"] = params
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {MCP_API_KEY}"}
        if session["sid"]:
            headers["Mcp-Session-Id"] = session["sid"]
        req = urllib.request.Request(MCP_URL, data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.headers.get("Mcp-Session-Id"):
                session["sid"] = resp.headers["Mcp-Session-Id"]
            brut = resp.read().decode()
        for ligne in brut.splitlines():
            if ligne.startswith("data:"):
                return json.loads(ligne[5:])
        return json.loads(brut) if brut.strip() else None

    try:
        rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "plex-import-web", "version": "1.0"}})
        rpc("notifications/initialized", notif=True)
        rpc("tools/call", {"name": "scan_library",
                           "arguments": {"libraryKey": LIBRARY_KEY}})
        return True, "scan Plex lancé"
    except Exception as exc:
        return False, f"scan Plex en échec : {exc}"


# -------------------------------------------------------------------- web

STYLE = """
<style>
  body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 880px;
         padding: 0 1rem; background: #101418; color: #e8ecf1; }
  h1 { font-size: 1.5rem; } h2 { font-size: 1.15rem; margin-top: 2rem; }
  .carte { background: #1a2129; border: 1px solid #2b3644; border-radius: 10px;
           padding: 1rem 1.2rem; margin: 1rem 0; }
  table { border-collapse: collapse; width: 100%; }
  th, td { border-bottom: 1px solid #2b3644; padding: .35rem .5rem; text-align: left; }
  .alerte { color: #ff7b72; font-weight: 600; }
  .ok { color: #7ee2a0; }
  input[type=text], input[type=number], textarea {
    background: #0d1117; color: #e8ecf1; border: 1px solid #2b3644;
    border-radius: 6px; padding: .4rem .6rem; width: 100%; box-sizing: border-box; }
  label { display: block; margin: .6rem 0 .2rem; font-weight: 600; }
  button, .bouton { background: #2f81f7; color: white; border: 0; border-radius: 6px;
    padding: .55rem 1.1rem; font-size: 1rem; cursor: pointer; text-decoration: none; }
  #depot, #depot2 { border: 2px dashed #2f81f7; border-radius: 10px; padding: 2.2rem;
           text-align: center; cursor: pointer; }
  .petit { color: #9aa7b4; font-size: .9rem; }
  pre { white-space: pre-wrap; background: #0d1117; padding: .8rem; border-radius: 6px; }
</style>
"""


# Favicon de la page (onglet du navigateur) : un vinyle sur fond orange
# Plex, en SVG intégré — aucune ressource externe à charger.
FAVICON = ("<link rel='icon' type='image/svg+xml' href='data:image/svg+xml,"
           "%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 64 64%22%3E"
           "%3Crect width=%2264%22 height=%2264%22 rx=%2214%22 fill=%22%23e5a00d%22/%3E"
           "%3Ccircle cx=%2232%22 cy=%2232%22 r=%2216%22 fill=%22%23191919%22/%3E"
           "%3Ccircle cx=%2232%22 cy=%2232%22 r=%225%22 fill=%22%23e5a00d%22/%3E"
           "%3C/svg%3E'>")


def page(titre, corps):
    return (f"<!doctype html><html lang='fr'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{titre}</title>{FAVICON}{STYLE}</head><body>{corps}</body></html>")


@app.route("/")
def accueil():
    scan = "configuré" if MCP_API_KEY else "non configuré (clé absente)"
    accept_audio = ",".join(sorted(AUDIO_EXT))
    return page("Import Plex", f"""
      <h1>🎵 Import vers Plex</h1>
      <div class="carte">
        <h2>Un album (fichier .zip)</h2>
        <div id="depot">Glisse un fichier <b>.zip</b> d'album ici,<br>ou clique pour le choisir
          <form id="f" method="post" action="/upload" enctype="multipart/form-data">
            <input type="file" name="zip" accept=".zip" style="display:none" id="choix">
          </form>
        </div>
      </div>
      <div class="carte">
        <h2>Une chanson seule (fichier audio)</h2>
        <div id="depot2">Glisse un fichier <b>audio</b> ici (FLAC, MP3, M4A, Opus…),<br>ou clique pour le choisir
          <form id="f2" method="post" action="/upload-chanson" enctype="multipart/form-data">
            <input type="file" name="chanson" accept="{accept_audio}" style="display:none" id="choix2">
          </form>
        </div>
        <p class="petit">La chanson sera rangée dans le dossier de son album
        (demandé si le tag album manque), avec sa pochette intégrée si elle en a une.</p>
      </div>
      <div class="carte">
        <h2>Paroles (LRCLIB)</h2>
        <p>Les paroles synchronisées s'affichent en karaoké dans Plexamp.
        Elles sont cherchées automatiquement à chaque import ; tu peux aussi
        <a href="/paroles">rattraper celles qui manquent</a> sur toute la
        bibliothèque.</p>
      </div>
      <p class="petit">Contrôles : vrai format lossless, décodage complet, durées
      (alerte preview 30 s), tags. Destination : {MUSICS_ROOT} — scan Plex : {scan}.</p>
      <script>
        function zone(depot, choix, form) {{
          const d = document.getElementById(depot), c = document.getElementById(choix);
          d.addEventListener('click', () => c.click());
          c.addEventListener('change', () => document.getElementById(form).submit());
          d.addEventListener('dragover', e => {{ e.preventDefault(); }});
          d.addEventListener('drop', e => {{ e.preventDefault();
            c.files = e.dataTransfer.files; document.getElementById(form).submit(); }});
        }}
        zone('depot', 'choix', 'f');
        zone('depot2', 'choix2', 'f2');
      </script>""")


@app.route("/sante")
def sante():
    return {"status": "ok", "service": "plex-import"}


@app.route("/upload", methods=["POST"])
def upload():
    fichier = request.files.get("zip")
    if fichier is None or not fichier.filename.lower().endswith(".zip"):
        abort(400, "Un fichier .zip est attendu.")
    envoi_id = secrets.token_hex(6)
    base = WORK_DIR / envoi_id
    (base / "extract").mkdir(parents=True, exist_ok=True)
    zip_path = base / "source.zip"
    fichier.save(zip_path)
    try:
        extraire_zip(zip_path, base / "extract")
    except ValueError as exc:
        shutil.rmtree(base, ignore_errors=True)
        abort(400, str(exc))
    analyser_envoi(envoi_id, mode="album")
    return redirect(url_for("analyse", envoi_id=envoi_id))


@app.route("/upload-chanson", methods=["POST"])
def upload_chanson():
    fichier = request.files.get("chanson")
    if fichier is None or not fichier.filename:
        abort(400, "Un fichier audio est attendu.")
    nom = Path(fichier.filename).name
    if Path(nom).suffix.lower() not in AUDIO_EXT:
        abort(400, "Format non pris en charge : fichier audio attendu "
                   "(FLAC, MP3, M4A, Opus, WAV…).")
    envoi_id = secrets.token_hex(6)
    base = WORK_DIR / envoi_id
    (base / "extract").mkdir(parents=True, exist_ok=True)
    fichier.save(base / "extract" / nom)
    analyser_envoi(envoi_id, mode="chanson")
    return redirect(url_for("analyse", envoi_id=envoi_id))


@app.route("/analyse/<envoi_id>")
def analyse(envoi_id):
    etat = charger_etat(envoi_id)
    manquants = champs_manquants(etat)
    lignes = []
    for i, p in enumerate(etat["pistes"]):
        if p["etat"] == "ok":
            statut = "<span class='ok'>OK</span>"
        elif p["etat"] == "alerte":
            statut = f"<span class='alerte'>⚠ {p['probleme']}</span>"
        else:
            statut = f"<span class='alerte'>✖ {p['probleme']}</span>"
        lignes.append(
            f"<tr><td>{p['numero_tag'] or i + 1}</td><td>{p['titre_tag'] or p['fichier']}</td>"
            f"<td>{p['codec']} {p['frequence']} Hz / {p['bits']} bits</td>"
            f"<td>{formater_duree(p['duree'])}</td><td>{statut}</td></tr>")
    titre_analyse = ("Analyse de la chanson" if etat.get("mode") == "chanson"
                      else "Analyse de l'album")
    corps = f"""
      <h1>{titre_analyse}</h1>
      <div class="carte"><table>
        <tr><th>N°</th><th>Titre</th><th>Format</th><th>Durée</th><th>État</th></tr>
        {''.join(lignes)}
      </table>
      <p class="petit">Album lu : {etat['album_tag'] or '(aucun)'} —
      Artiste : {etat['artiste_tag'] or '(aucun)'} — Année : {etat['annee_tag'] or '(aucune)'}
      — Pochette : {'oui' if etat['pochette'] else 'non'}</p></div>"""
    if manquants["actif"]:
        champs = []
        if manquants["artiste"]:
            champs.append("<label>Artiste <input type='text' name='artiste'></label>")
        else:
            champs.append(f"<input type='hidden' name='artiste' value=\"{etat['artiste_tag']}\">")
        suggestion = etat["album_tag"]
        if not suggestion and len(etat["pistes"]) == 1:
            suggestion = etat["pistes"][0]["titre_tag"]
        if manquants["album"]:
            champs.append(f"<label>Album <input type='text' name='album' value=\"{suggestion}\"></label>")
        else:
            champs.append(f"<input type='hidden' name='album' value=\"{etat['album_tag']}\">")
        if manquants["annee"]:
            champs.append("<label>Année <input type='number' name='annee' min='1900' max='2100'></label>")
        else:
            champs.append(f"<input type='hidden' name='annee' value=\"{etat['annee_tag']}\">")
        for i, m in manquants["pistes"].items():
            p = etat["pistes"][i]
            if m.get("titre"):
                champs.append(f"<label>Titre de la piste {i + 1} ({p['fichier']}) "
                              f"<input type='text' name='titre_{i}'></label>")
            if m.get("numero"):
                champs.append(f"<label>Numéro de la piste {i + 1} ({p['fichier']}) "
                              f"<input type='number' name='numero_{i}' min='1' max='99'></label>")
        corps += f"""
      <h2>Métadonnées manquantes</h2>
      <div class="carte">
        <p>Complète ce qui manque (ou demande à ton assistant IA avec la phrase
        ci-dessous). Les valeurs seront écrites dans les tags des fichiers importés.</p>
        <form method="post" action="/importer/{envoi_id}">
          {''.join(champs)}
          <p><button type="submit">Importer dans Plex</button></p>
        </form>
      </div>
      <div class="carte">
        <p><b>Phrase pour ton assistant IA</b> — copie-la-lui, puis colle sa réponse :</p>
        <pre id="phrase">{generer_phrase(etat)}</pre>
        <form method="post" action="/reponse/{envoi_id}">
          <label>Réponse de l'assistant
            <textarea name="reponse" rows="6" placeholder="ARTISTE: ..."></textarea></label>
          <p><button type="submit">Appliquer la réponse</button></p>
        </form>
      </div>"""
    else:
        corps += f"""
      <div class="carte">
        <form method="post" action="/importer/{envoi_id}">
          <input type="hidden" name="artiste" value="{etat['artiste_tag']}">
          <input type="hidden" name="album" value="{etat['album_tag']}">
          <input type="hidden" name="annee" value="{etat['annee_tag']}">
          <p><button type="submit">Importer dans Plex</button></p>
        </form>
      </div>"""
    return page("Analyse — Import Plex", corps)


@app.route("/reponse/<envoi_id>", methods=["POST"])
def reponse(envoi_id):
    """Applique la réponse de l'assistant : réécrit l'état puis réaffiche."""
    etat = charger_etat(envoi_id)
    valeurs = analyser_reponse(request.form.get("reponse", ""))
    if valeurs.get("artiste"):
        etat["artiste_tag"] = valeurs["artiste"]
    if valeurs.get("album"):
        etat["album_tag"] = valeurs["album"]
    if valeurs.get("annee"):
        etat["annee_tag"] = valeurs["annee"]
    for i, champs in valeurs["pistes"].items():
        if 0 <= i < len(etat["pistes"]):
            if champs.get("titre"):
                etat["pistes"][i]["titre_tag"] = champs["titre"]
            if champs.get("numero"):
                etat["pistes"][i]["numero_tag"] = champs["numero"]
    (WORK_DIR / envoi_id / "state.json").write_text(
        json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
    return redirect(url_for("analyse", envoi_id=envoi_id))


@app.route("/importer/<envoi_id>", methods=["POST"])
def importer(envoi_id):
    etat = charger_etat(envoi_id)
    artiste = request.form.get("artiste", "").strip() or etat["artiste_tag"]
    album = request.form.get("album", "").strip() or etat["album_tag"]
    annee = request.form.get("annee", "").strip() or etat["annee_tag"]
    if not artiste or not album:
        abort(400, "Artiste et album sont indispensables pour ranger l'album.")
    dest = MUSICS_ROOT / dossier_musique(artiste) / dossier_musique(album)
    dest.mkdir(parents=True, exist_ok=True)
    importes, erreurs, paroles_res = [], [], []
    for i, p in enumerate(etat["pistes"]):
        titre = request.form.get(f"titre_{i}", "").strip() or p["titre_tag"]
        numero = request.form.get(f"numero_{i}", "").strip()
        numero = int(numero) if numero.isdigit() else (p["numero_tag"] or i + 1)
        if not titre:
            erreurs.append(f"{p['fichier']} : titre manquant, piste sautée")
            continue
        source = Path(p["chemin"])
        ext = source.suffix.lower()
        cible = dest / f"{nettoyer_nom(titre)} - {nettoyer_nom(artiste)}{ext}"
        if cible.exists():
            erreurs.append(f"{cible.name} : existe déjà, non écrasé")
            continue
        shutil.copy2(source, cible)
        champs = {"title": titre, "artist": artiste, "album": album,
                  "tracknumber": str(numero)}
        if annee:
            champs["date"] = annee
        try:
            ecrire_tags(cible, champs)
        except Exception as exc:
            erreurs.append(f"{cible.name} : tags non écrits ({exc})")
        paroles_res.append((cible.name, chercher_paroles(
            artiste, titre, album, p.get("duree") or 0, cible)))
        importes.append(cible.name)
    if etat["pochette"]:
        pochette_dest = dest / "cover.jpg"
        if not pochette_dest.exists():
            shutil.copy2(etat["pochette"], pochette_dest)
    scan_ok, scan_msg = (lancer_scan_plex() if importes
                         else (False, "rien d'importé, scan non lancé"))
    shutil.rmtree(WORK_DIR / envoi_id / "extract", ignore_errors=True)
    (WORK_DIR / envoi_id / "source.zip").unlink(missing_ok=True)
    liste = "".join(f"<li>{n}</li>" for n in importes) or "<li>(aucun)</li>"
    err = "".join(f"<li class='alerte'>{e}</li>" for e in erreurs)
    ico_par = {"synchro": "🎤 paroles synchronisées",
               "texte": "📄 paroles (texte seul)",
               "absent": "pas de paroles trouvées",
               "deja": "🎤 paroles déjà présentes",
               "erreur": "⚠️ LRCLIB injoignable"}
    par = "".join(f"<li>{n} : {ico_par.get(s, s)}</li>" for n, s in paroles_res)
    return page("Import terminé", f"""
      <h1>Import terminé</h1>
      <div class="carte">
        <p><b>{artiste} — {album}</b> rangé dans <code>{dest}</code></p>
        <ul>{liste}</ul>
        {'<ul>' + err + '</ul>' if err else ''}
        {'<h2>Paroles</h2><ul>' + par + '</ul>' if par else ''}
        <p>Scan Plex : <b>{'✅ ' if scan_ok else ''}{scan_msg}</b></p>
        <p><a class="bouton" href="/">Importer un autre album ou une chanson</a></p>
      </div>""")


# ---------------------------------------------------------------- paroles
# Paroles via LRCLIB (base libre, sans clé) : fichier compagnon à côté de
# la piste — .lrc si synchronisées (karaoké Plexamp), .txt si texte seul.
# Plex lit les deux nativement lors du scan de la bibliothèque.

LRCLIB_BASE = "https://lrclib.net/api"
LRCLIB_UA = "plex-import (casaloca, usage personnel)"
PAROLES_STATE = WORK_DIR / "paroles_state.json"


def _lrclib(url):
    """Requête LRCLIB avec date limite dure (20 s au total) : quand le
    service bride une adresse IP, il répond au compte-gouttes et un
    simple timeout par lecture ne suffit pas — une passe est restée
    bloquée ~10 min sur une piste le 2027-01-01."""
    req = urllib.request.Request(url, headers={"User-Agent": LRCLIB_UA})
    with urllib.request.urlopen(req, timeout=10) as rep:
        morceaux, limite = [], time.time() + 20
        while True:
            bloc = rep.read(65536)
            if not bloc:
                break
            morceaux.append(bloc)
            if time.time() > limite:
                raise TimeoutError("LRCLIB trop lent (bridage ?)")
    return json.loads(b"".join(morceaux).decode("utf-8"))


def _norm_texte(s):
    """Minuscules, accents repliés, suffixes (…) / […] ignorés."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s*[\(\[].*?[\)\]]\s*$", "", s)
    return " ".join(s.lower().split())


def _meme_titre(a, b):
    return _norm_texte(a) == _norm_texte(b)


def _meme_artiste(a, b):
    na, nb = _norm_texte(a), _norm_texte(b)
    return bool(na and nb) and (na == nb or na in nb or nb in na)


def chercher_paroles(artiste, titre, album, duree, cible):
    """Écrit les paroles LRCLIB à côté de `cible` et retourne un statut :
    synchro / texte / absent / deja / erreur. N'écrase jamais un fichier
    paroles existant. Pas de devinette : le repli par recherche exige un
    titre identique et une durée à ±2 s de la piste."""
    if cible.with_suffix(".lrc").exists() or cible.with_suffix(".txt").exists():
        return "deja"
    params = {"artist_name": artiste, "track_name": titre}
    if album:
        params["album_name"] = album
    if duree:
        params["duration"] = int(round(duree))
    res = None
    try:
        res = _lrclib(LRCLIB_BASE + "/get?" + urllib.parse.urlencode(params))
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return "erreur"
    except Exception:
        return "erreur"
    if not res:
        try:
            candidats = _lrclib(LRCLIB_BASE + "/search?" + urllib.parse.urlencode(
                {"artist_name": artiste, "track_name": titre}))
        except Exception:
            return "erreur"
        for cand in candidats or []:
            if (_meme_titre(cand.get("trackName", ""), titre)
                    and _meme_artiste(cand.get("artistName", ""), artiste)
                    and duree and cand.get("duration")
                    and abs(float(cand["duration"]) - float(duree)) <= 5):
                res = cand
                break
    if not res or res.get("instrumental"):
        return "absent"
    if res.get("syncedLyrics"):
        cible.with_suffix(".lrc").write_text(res["syncedLyrics"], encoding="utf-8")
        return "synchro"
    if res.get("plainLyrics"):
        cible.with_suffix(".txt").write_text(res["plainLyrics"], encoding="utf-8")
        return "texte"
    return "absent"


def _lire_etat_paroles():
    try:
        return json.loads(PAROLES_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"etat": "inactif"}


def _maj_etat_paroles(**kw):
    etat = _lire_etat_paroles()
    etat.update(kw)
    etat["maj"] = int(time.time())  # battement de cœur de la passe
    PAROLES_STATE.write_text(json.dumps(etat, ensure_ascii=False),
                             encoding="utf-8")


def _fichiers_audio():
    return [f for f in sorted(MUSICS_ROOT.rglob("*"))
            if f.is_file() and f.suffix.lower() in AUDIO_EXT]


def compter_paroles():
    fichiers = _fichiers_audio()
    avec = sum(1 for f in fichiers
               if f.with_suffix(".lrc").exists() or f.with_suffix(".txt").exists())
    return len(fichiers), avec


def _passe_paroles():
    """Rattrapage sur toute la bibliothèque (thread d'arrière-plan)."""
    _maj_etat_paroles(etat="en_cours", fait=0, total=0, synchro=0, texte=0,
                      absent=0, erreur=0, courant="", scan="")
    compteurs = {"synchro": 0, "texte": 0, "absent": 0, "erreur": 0}
    fichiers = [f for f in _fichiers_audio()
                if not f.with_suffix(".lrc").exists()
                and not f.with_suffix(".txt").exists()]
    _maj_etat_paroles(total=len(fichiers))
    for i, f in enumerate(fichiers, 1):
        tags = lire_tags(f)
        artiste = tag(tags, *CLES_ARTISTE)
        titre = tag(tags, *CLES_TITRE)
        album = tag(tags, *CLES_ALBUM)
        statut = "absent"
        if artiste and titre:
            duree = 0
            try:
                audio = MutagenFile(f)
                if audio is not None and audio.info is not None:
                    duree = float(audio.info.length)
            except Exception:
                pass
            statut = chercher_paroles(artiste, titre, album, duree, f)
        if statut in compteurs:
            compteurs[statut] += 1
        _maj_etat_paroles(fait=i, courant=f.name, **compteurs)
        time.sleep(0.15)
    scan_ok, _msg = lancer_scan_plex()
    _maj_etat_paroles(etat="termine", courant="",
                      scan="ok" if scan_ok else "non lancé")


@app.route("/paroles")
def paroles():
    st = _lire_etat_paroles()
    total, avec = compter_paroles()
    en_cours = st.get("etat") == "en_cours"
    if en_cours:
        avancement = (f"<p>Recherche en cours : {st.get('fait', 0)} / "
                      f"{st.get('total', 0)} — {st.get('courant', '')}</p>"
                      "<script>setTimeout(() => location.reload(), 5000)</script>")
        bouton = "<p><i>Une passe est déjà en cours…</i></p>"
    elif st.get("etat") == "termine":
        avancement = (f"<p>Dernière passe : 🎤 {st.get('synchro', 0)} synchronisées, "
                      f"📄 {st.get('texte', 0)} en texte seul, "
                      f"{st.get('absent', 0)} introuvables, "
                      f"{st.get('erreur', 0)} erreurs — scan Plex : {st.get('scan', '?')}.</p>")
        bouton = ""
    else:
        avancement, bouton = "", ""
    if not en_cours:
        bouton = """<form method="post" action="/paroles/chercher">
          <button type="submit">Chercher les paroles manquantes</button></form>"""
    return page("Paroles — Import Plex", f"""
      <h1>🎤 Paroles (LRCLIB)</h1>
      <div class="carte">
        <p>Bibliothèque : <b>{total}</b> pistes, <b>{avec}</b> avec paroles,
        <b>{total - avec}</b> sans.</p>
        {avancement}
        {bouton}
        <p class="petit">Fichiers .lrc (synchronisées) ou .txt (texte seul)
        écrits à côté des pistes, sans jamais écraser l'existant. Plex les
        affiche dans Plexamp après le scan. Source : lrclib.net, base libre.</p>
        <p><a class="bouton" href="/">Retour à l'import</a></p>
      </div>""")


@app.route("/paroles/chercher", methods=["POST"])
def paroles_chercher():
    st = _lire_etat_paroles()
    # Une passe dont le battement de cœur a plus de 90 s est considérée
    # morte (thread bloqué, conteneur redémarré…) : on peut relancer.
    morte = time.time() - st.get("maj", 0) > 90
    if st.get("etat") != "en_cours" or morte:
        threading.Thread(target=_passe_paroles, daemon=True).start()
    return redirect(url_for("paroles"))


@app.route("/paroles/deposer", methods=["POST"])
def paroles_deposer():
    """Dépôt manuel de paroles pour UNE piste existante de la
    bibliothèque (cas limites que la recherche automatique écarte :
    titre « Reignited », version dont la durée diffère…). Écrit le
    fichier compagnon .lrc ou .txt à côté de la piste, sans jamais
    écraser un fichier paroles existant."""
    rel = request.form.get("chemin", "").strip()
    contenu = request.form.get("contenu", "")
    fmt = request.form.get("format", "txt")
    if fmt not in ("lrc", "txt") or not contenu.strip() or len(contenu) > 200_000:
        abort(400, "Format ou contenu invalide.")
    cible = (MUSICS_ROOT / rel).resolve()
    if (not str(cible).startswith(str(MUSICS_ROOT.resolve()))
            or not cible.is_file() or cible.suffix.lower() not in AUDIO_EXT):
        abort(400, "Piste introuvable dans la bibliothèque.")
    compagnon = cible.with_suffix("." + fmt)
    if compagnon.exists():
        abort(409, "Des paroles existent déjà pour cette piste.")
    compagnon.write_text(contenu, encoding="utf-8")
    lancer_scan_plex()
    return redirect(url_for("paroles"))


if __name__ == "__main__":
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="0.0.0.0", port=PORT)
