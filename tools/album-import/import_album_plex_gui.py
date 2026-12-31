#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
import_album_plex_gui.py — Importe un album (zip) dans Plex, avec interface.

Utilisation :
  1. Lance le script (double-clic sur import_album_plex_gui.bat).
  2. Glisse ton .zip dans la fenêtre (ou bouton "Choisir un zip…").
  3. L'analyse s'affiche : vérification FLAC (codec réel, décodage,
     fréquence/bits), durées, tags — alertes en rouge (⚠ si une piste
     fait moins de 60 s : probable extrait de 30 s).
  4. Métadonnées manquantes : si le zip ne permet pas de connaître
     l'artiste, l'album, l'année ou le titre/numéro d'une piste (cas
     typique : une seule chanson sans tags), le panneau "Métadonnées"
     te demande ce qui manque. Bouton "Phrase pour ton assistant IA" : le
     script génère une phrase toute prête à lui envoyer ; colle sa
     réponse dans la zone prévue et clique "Appliquer la réponse",
     les champs se remplissent tout seuls. Les valeurs saisies sont
     aussi écrites dans les tags des fichiers importés.
  5. Bouton "Importer dans Plex" : copie rangée comme la bibliothèque
     (<Artiste>\<Album>\<Titre> - <Artiste>.flac) sur le NAS.
  6. Bouton "Lancer le scan Plex" : déclenche le scan via le MCP
     (la clé MCP est demandée, jamais enregistrée).
  7. Bouton "Supprimer le zip source" si tu veux faire le ménage.

Prérequis (une seule fois) :
  - Python 3 : https://www.python.org/downloads/ (cocher "Add to PATH")
  - ffmpeg + ffprobe :  winget install Gyan.FFmpeg
  - Pour le glisser-déposer :  pip install tkinterdnd2
    (sans lui, la fenêtre marche quand même, via le bouton Parcourir)

Réglage : RACINE_MUSIQUE_NAS ci-dessous (chemin du dossier "musics" du
NAS vu depuis Windows), modifiable aussi directement dans la fenêtre.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_DISPONIBLE = True
except Exception:
    DND_DISPONIBLE = False

# ======================= RÉGLAGES =======================
RACINE_MUSIQUE_NAS = ""          # ex. r"Z:\musics" ou r"\\192.168.1.X\medias\musics"
URL_MCP_PLEX = "https://VOTRE-ADRESSE-MCP/mcp"   # <-- ton adresse MCP Plex
CLE_BIBLIOTHEQUE_MUSIQUE = "3"
DUREE_MIN_PISTE = 60
# =========================================================

EXTENSIONS_AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".alac"}
EXTENSIONS_INTERDITES = {".exe", ".bat", ".cmd", ".dll", ".scr", ".ps1", ".vbs", ".js", ".msi", ".com"}


# ------------------- logique (sans interface) -------------------

def lancer(cmd):
    creationflags = 0x08000000 if sys.platform == "win32" else 0  # pas de fenêtre console
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=creationflags)


def nettoyer_dossier(nom):
    return re.sub(r'[<>:"/\\|?*]', "", nom or "").strip().replace(" ", "_")


def nettoyer_fichier(nom):
    return re.sub(r'[<>:"/\\|?*]', "", nom or "").strip()


def extraire_zip(chemin_zip, dossier_cible):
    with zipfile.ZipFile(chemin_zip) as z:
        for info in z.infolist():
            if not info.filename or info.filename.endswith("/"):
                continue
            if Path(info.filename).suffix.lower() in EXTENSIONS_INTERDITES:
                raise ValueError(f"Fichier interdit dans le zip : {info.filename}")
            cible = (dossier_cible / info.filename).resolve()
            if not str(cible).startswith(str(dossier_cible.resolve())):
                raise ValueError(f"Chemin suspect dans le zip : {info.filename}")
        z.extractall(dossier_cible)
    return [p for p in dossier_cible.rglob("*") if p.is_file()]


def probe(path):
    r = lancer(["ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(path)])
    return json.loads(r.stdout) if r.returncode == 0 else None


def analyser(fichiers_audio):
    """Renvoie (rapports, artiste, album, annee) lus dans les tags (None si absents)."""
    rapports = []
    for f in fichiers_audio:
        info = probe(f)
        if info is None:
            rapports.append({"fichier": f, "probleme": "illisible par ffprobe"})
            continue
        flux = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
        fmt = info.get("format", {})
        tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
        rep = {
            "fichier": f,
            "codec": flux.get("codec_name", "?"),
            "frequence": flux.get("sample_rate", "?"),
            "bits": flux.get("bits_per_raw_sample") or flux.get("bits_per_sample") or "?",
            "duree": float(fmt.get("duration") or 0),
            "titre": tags.get("title"), "artiste": tags.get("artist"),
            "artiste_album": tags.get("album_artist"), "album": tags.get("album"),
            "date": tags.get("date", ""), "piste": tags.get("track", ""),
            "probleme": None, "alertes": [],
        }
        if f.suffix.lower() == ".flac" and rep["codec"] != "flac":
            rep["probleme"] = f"extension .flac mais codec = {rep['codec']}"
        else:
            if rep["codec"] == "flac":
                d = lancer(["ffmpeg", "-v", "error", "-xerror", "-i", str(f), "-f", "null", "-"])
                if d.returncode != 0:
                    rep["alertes"].append("erreur de décodage")
            if rep["duree"] < DUREE_MIN_PISTE:
                rep["alertes"].append(f"durée suspecte ({rep['duree']:.0f} s) — extrait ?")
        rapports.append(rep)
    bons = [r for r in rapports if not r.get("probleme")]
    artiste = album = annee = None
    if bons:
        artiste = bons[0].get("artiste_album") or bons[0].get("artiste")
        album = bons[0].get("album")
        annee = (bons[0].get("date") or "")[:4] or None
    return rapports, artiste, album, annee


def numero_piste(rep, defaut=999):
    m = re.match(r"\s*(\d+)", rep.get("piste") or "")
    return int(m.group(1)) if m else defaut


def champs_manquants(rapports, artiste, album, annee):
    """Ce que le script ne peut pas deviner et doit demander.
    Renvoie (globaux, pistes) : globaux = liste parmi
    ['artiste','album','annee'] ; pistes = {index: ['titre'/'numero']}."""
    globaux = []
    if not artiste:
        globaux.append("artiste")
    if not album:
        globaux.append("album")
    if not annee:
        globaux.append("annee")
    pistes = {}
    for i, rep in enumerate(rapports):
        manque = []
        if not rep.get("titre"):
            manque.append("titre")
        if numero_piste(rep) == 999:
            manque.append("numero")
        if manque:
            pistes[i] = manque
    return globaux, pistes


def generer_phrase(rapports, artiste, album, annee):
    """La phrase à envoyer à ton assistant IA, avec le format de réponse imposé."""
    globaux, pistes = champs_manquants(rapports, artiste, album, annee)
    lignes = ["Assistant IA, il me manque des métadonnées pour importer un zip dans Plex. "
              "Réponds-moi UNIQUEMENT avec les lignes du format ci-dessous, "
              "une valeur par ligne (laisse vide si tu ne sais pas) :", ""]
    noms = {"artiste": "ARTISTE", "album": "ALBUM", "annee": "ANNEE"}
    for g in globaux:
        lignes.append(f"{noms[g]}: ")
    for i in sorted(pistes):
        for champ in pistes[i]:
            lignes.append(f"PISTE {i + 1} {'TITRE' if champ == 'titre' else 'NUMERO'}: ")
    lignes += ["", "Ce que le script a trouvé :"]
    for i, rep in enumerate(rapports):
        d = rep.get("duree") or 0
        lignes.append(f"- Piste {i + 1} : fichier « {rep['fichier'].name} » "
                      f"({int(d // 60)}:{int(d % 60):02d}), "
                      f"titre actuel : {rep.get('titre') or '(manquant)'}, "
                      f"numéro : {rep.get('piste') or '(manquant)'}")
    lignes.append(f"- Tags communs : artiste : {artiste or '(manquant)'}, "
                  f"album : {album or '(manquant)'}, année : {annee or '(manquante)'}")
    if len(rapports) == 1:
        lignes.append("- C'est une chanson seule (single) : si elle n'a pas d'album, "
                      "donne-moi le titre du single comme ALBUM.")
    return "\n".join(lignes)


def appliquer_reponse(texte):
    """Parse la réponse de l'assistant. Renvoie
    (globaux, pistes) : {'artiste':…, 'album':…, 'annee':…} et
    {index: {'titre':…, 'numero':…}} (index base 0)."""
    globaux, pistes = {}, {}
    for ligne in texte.splitlines():
        m = re.match(r"\s*(ARTISTE|ALBUM|ANNEE)\s*:\s*(.+?)\s*$", ligne, re.IGNORECASE)
        if m:
            globaux[m.group(1).lower()] = m.group(2)
            continue
        m = re.match(r"\s*PISTE\s+(\d+)\s+(TITRE|NUMERO)\s*:\s*(.+?)\s*$", ligne, re.IGNORECASE)
        if m:
            idx = int(m.group(1)) - 1
            champ = "titre" if m.group(2).upper() == "TITRE" else "numero"
            pistes.setdefault(idx, {})[champ] = m.group(3)
    return globaux, pistes


def ecrire_et_copier(rep, dest, artiste, album, annee, titre, numero):
    """Copie le fichier vers dest en (ré)écrivant les tags utiles."""
    meta = []
    for cle, val in (("title", titre), ("artist", artiste), ("album_artist", artiste),
                     ("album", album), ("date", annee),
                     ("track", str(numero) if numero else None)):
        if val:
            meta += ["-metadata", f"{cle}={val}"]
    if meta and rep["fichier"].suffix.lower() in (".flac", ".mp3", ".m4a", ".ogg", ".opus"):
        r = lancer(["ffmpeg", "-y", "-v", "error", "-i", str(rep["fichier"]),
                    "-c", "copy", *meta, str(dest)])
        if r.returncode == 0:
            return True
    shutil.copy2(rep["fichier"], dest)
    return False


def lancer_scan_plex(cle):
    entetes = {"Authorization": f"Bearer {cle}", "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    session = {"id": None}

    def rpc(methode, params=None, notif=False):
        corps = {"jsonrpc": "2.0", "method": methode}
        if not notif:
            corps["id"] = 1
        if params:
            corps["params"] = params
        h = dict(entetes)
        if session["id"]:
            h["Mcp-Session-Id"] = session["id"]
        req = urllib.request.Request(URL_MCP_PLEX, data=json.dumps(corps).encode(),
                                     headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=30) as rep:
            session["id"] = rep.headers.get("Mcp-Session-Id") or session["id"]
            txt = rep.read().decode("utf-8", "replace")
            for ligne in txt.splitlines():
                if ligne.startswith("data:"):
                    return json.loads(ligne[5:].strip())
            return json.loads(txt) if txt.strip() else {}

    rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "import-album-gui", "version": "1.1"}})
    rpc("notifications/initialized", notif=True)
    res = rpc("tools/call", {"name": "scan_library",
                             "arguments": {"libraryKey": CLE_BIBLIOTHEQUE_MUSIQUE}})
    return res["result"]["content"][0]["text"]


# ------------------- interface -------------------

class Application(tk.Frame):
    def __init__(self, maitre):
        super().__init__(maitre, padx=12, pady=10)
        self.pack(fill="both", expand=True)
        self.zip_path = None
        self.rapports = None
        self.artiste = self.album = self.annee = None
        self.pochette = None
        self.tmpdir = None
        self.entrees_pistes = {}   # index -> {"titre": Entry, "numero": Entry}
        self._construire()

    def _construire(self):
        self.zone = tk.Label(self, relief="groove", pady=14,
                             text="Glisse ton fichier .zip ici\n(ou clique sur « Choisir un zip… »)",
                             font=("Segoe UI", 12))
        self.zone.pack(fill="x")
        if DND_DISPONIBLE:
            self.zone.drop_target_register(DND_FILES)
            self.zone.dnd_bind("<<Drop>>", self._sur_drop)
        else:
            self.zone.config(text="Choisis ton fichier .zip avec le bouton ci-dessous\n"
                                  "(glisser-déposer : pip install tkinterdnd2)")

        barre = tk.Frame(self)
        barre.pack(fill="x", pady=8)
        tk.Button(barre, text="Choisir un zip…", command=self._choisir).pack(side="left")
        self.lbl_zip = tk.Label(barre, text="Aucun fichier", anchor="w")
        self.lbl_zip.pack(side="left", padx=10)

        self.lbl_album = tk.Label(self, text="", font=("Segoe UI", 11, "bold"), anchor="w")
        self.lbl_album.pack(fill="x")

        colonnes = ("piste", "titre", "format", "duree", "etat")
        self.table = ttk.Treeview(self, columns=colonnes, show="headings", height=10)
        for col, txt, largeur in (("piste", "N°", 40), ("titre", "Titre", 300),
                                  ("format", "Format", 130), ("duree", "Durée", 60),
                                  ("etat", "État", 260)):
            self.table.heading(col, text=txt)
            self.table.column(col, width=largeur)
        self.table.tag_configure("alerte", background="#ffe3e3")
        self.table.tag_configure("manquant", background="#fff3cd")
        self.table.pack(fill="both", expand=True)

        # --- Panneau métadonnées (toujours visible, champs pré-remplis) ---
        meta = tk.LabelFrame(self, text="Métadonnées (modifiables — écrites dans les fichiers à l'import)")
        meta.pack(fill="x", pady=6)
        self.var_artiste = tk.StringVar()
        self.var_album = tk.StringVar()
        self.var_annee = tk.StringVar()
        for etiquette, var, largeur in (("Artiste :", self.var_artiste, 26),
                                        ("Album :", self.var_album, 30),
                                        ("Année :", self.var_annee, 8)):
            tk.Label(meta, text=etiquette).pack(side="left", padx=(8, 2))
            tk.Entry(meta, textvariable=var, width=largeur).pack(side="left")
        self.cadre_pistes = tk.Frame(self)
        self.cadre_pistes.pack(fill="x")

        aide = tk.LabelFrame(self, text="Demander à ton assistant IA")
        aide.pack(fill="x", pady=4)
        ligne_btn = tk.Frame(aide)
        ligne_btn.pack(fill="x")
        tk.Button(ligne_btn, text="Générer la phrase pour ton assistant IA",
                  command=self._generer_phrase).pack(side="left", padx=4, pady=2)
        tk.Button(ligne_btn, text="Copier la phrase", command=self._copier_phrase).pack(side="left")
        tk.Button(ligne_btn, text="Appliquer la réponse collée ci-dessous",
                  command=self._appliquer_reponse).pack(side="left", padx=4)
        self.txt_phrase = ScrolledText(aide, height=5, font=("Consolas", 9))
        self.txt_phrase.pack(fill="both", expand=True, padx=4, pady=2)

        dest = tk.Frame(self)
        dest.pack(fill="x", pady=6)
        tk.Label(dest, text="Dossier musique du NAS :").pack(side="left")
        self.var_dest = tk.StringVar(value=RACINE_MUSIQUE_NAS)
        tk.Entry(dest, textvariable=self.var_dest).pack(side="left", fill="x", expand=True, padx=6)

        boutons = tk.Frame(self)
        boutons.pack(fill="x", pady=4)
        self.btn_import = tk.Button(boutons, text="Importer dans Plex", state="disabled",
                                    command=self._importer)
        self.btn_import.pack(side="left")
        self.btn_scan = tk.Button(boutons, text="Lancer le scan Plex", state="disabled",
                                  command=self._scan)
        self.btn_scan.pack(side="left", padx=6)
        self.btn_suppr = tk.Button(boutons, text="Supprimer le zip source", state="disabled",
                                   command=self._supprimer_zip)
        self.btn_suppr.pack(side="left")

        self.journal = ScrolledText(self, height=6, font=("Consolas", 9))
        self.journal.pack(fill="both", expand=True, pady=(6, 0))
        self.log("Prêt. Prérequis : ffmpeg installé (winget install Gyan.FFmpeg).")

    def log(self, texte):
        self.journal.insert("end", texte + "\n")
        self.journal.see("end")
        self.update_idletasks()

    # ---------- sélection + analyse ----------
    def _sur_drop(self, event):
        chemin = event.data.strip().strip("{}").split("} {")[0].strip("{}")
        self._charger(Path(chemin))

    def _choisir(self):
        chemin = filedialog.askopenfilename(title="Choisir l'album (zip)",
                                            filetypes=[("Archives zip", "*.zip")])
        if chemin:
            self._charger(Path(chemin))

    def _charger(self, chemin):
        if chemin.suffix.lower() != ".zip" or not chemin.is_file():
            messagebox.showerror("Fichier invalide", f"Pas un fichier .zip : {chemin}")
            return
        self.zip_path = chemin
        self.lbl_zip.config(text=f"{chemin.name} ({chemin.stat().st_size / 1_000_000:.0f} Mo)")
        self.btn_import.config(state="disabled")
        self.log(f"Analyse de {chemin.name} …")
        threading.Thread(target=self._analyser_en_fond, daemon=True).start()

    def _analyser_en_fond(self):
        try:
            if self.tmpdir:
                shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.tmpdir = tempfile.mkdtemp(prefix="import-album-")
            fichiers = extraire_zip(self.zip_path, Path(self.tmpdir))
            audio = [f for f in fichiers if f.suffix.lower() in EXTENSIONS_AUDIO]
            pochettes = [f for f in fichiers if f.name.lower() in ("cover.jpg", "cover.png", "folder.jpg")]
            if not audio:
                raise ValueError("Aucun fichier audio dans ce zip.")
            self.rapports, self.artiste, self.album, self.annee = analyser(audio)
            self.pochette = pochettes[0] if pochettes else None
            self.after(0, self._afficher_resultats)
        except Exception as e:
            self.after(0, lambda: (self.log(f"ERREUR : {e}"),
                                   messagebox.showerror("Analyse impossible", str(e))))

    def _afficher_resultats(self):
        for item in self.table.get_children():
            self.table.delete(item)
        for enfant in self.cadre_pistes.winfo_children():
            enfant.destroy()
        self.entrees_pistes = {}
        nb_alertes = 0
        duree_totale = 0
        globaux, pistes_manquantes = champs_manquants(self.rapports, self.artiste,
                                                      self.album, self.annee)
        for i, rep in enumerate(self.rapports):
            duree_totale += rep.get("duree") or 0
            manque = pistes_manquantes.get(i, [])
            if rep.get("probleme"):
                etat, tag = f"✗ {rep['probleme']}", "alerte"
                nb_alertes += 1
            elif rep.get("alertes"):
                etat, tag = "⚠ " + " ; ".join(rep["alertes"]), "alerte"
                nb_alertes += 1
            elif manque:
                etat, tag = "⚠ métadonnées manquantes : " + ", ".join(manque), "manquant"
            else:
                etat, tag = "✓ OK", ""
            d = rep.get("duree") or 0
            self.table.insert("", "end", tags=(tag,), values=(
                numero_piste(rep, i + 1), rep.get("titre") or rep["fichier"].name,
                f"{rep.get('codec', '?')} {rep.get('frequence', '?')} Hz / {rep.get('bits', '?')} bits",
                f"{int(d // 60)}:{int(d % 60):02d}", etat))
            if manque:
                ligne = tk.Frame(self.cadre_pistes)
                ligne.pack(fill="x", pady=1)
                tk.Label(ligne, text=f"Piste {i + 1} ({rep['fichier'].name}) :").pack(side="left")
                entrees = {}
                if "titre" in manque:
                    tk.Label(ligne, text="Titre :").pack(side="left", padx=(8, 2))
                    e = tk.Entry(ligne, width=34)
                    e.pack(side="left")
                    entrees["titre"] = e
                if "numero" in manque:
                    tk.Label(ligne, text="N° :").pack(side="left", padx=(8, 2))
                    e = tk.Entry(ligne, width=5)
                    e.insert(0, str(i + 1))
                    e.pack(side="left")
                    entrees["numero"] = e
                self.entrees_pistes[i] = entrees
        self.var_artiste.set(self.artiste or "")
        self.var_album.set(self.album or (self.rapports[0].get("titre") or "")
                           if len(self.rapports) == 1 else (self.album or ""))
        self.var_annee.set(self.annee or "")
        self.lbl_album.config(
            text=f"{self.artiste or '?'} — {self.album or '?'} ({self.annee or '?'}) · "
                 f"{len(self.rapports)} piste(s) · {int(duree_totale // 60)} min")
        self.log(f"Analyse terminée : {len(self.rapports)} piste(s), {nb_alertes} alerte(s), "
                 f"métadonnées manquantes : {len(globaux)} globale(s), "
                 f"{len(pistes_manquantes)} piste(s).")
        if globaux or pistes_manquantes:
            self.log("Complète les champs du panneau Métadonnées, ou génère la phrase "
                     "pour ton assistant IA ci-dessous.")
        if not self.var_dest.get().strip():
            self.log("⚠ Renseigne le dossier musique du NAS avant d'importer.")
        self.btn_import.config(state="normal")
        self.btn_suppr.config(state="normal")

    # ---------- phrase pour l'assistant IA ----------
    def _generer_phrase(self):
        if not self.rapports:
            messagebox.showinfo("Pas encore d'analyse", "Charge d'abord un zip.")
            return
        phrase = generer_phrase(self.rapports, self.var_artiste.get() or None,
                                self.var_album.get() or None, self.var_annee.get() or None)
        self.txt_phrase.delete("1.0", "end")
        self.txt_phrase.insert("1.0", phrase)
        self.log("Phrase générée : copie-la et envoie-la à ton assistant IA, puis colle sa "
                 "réponse ici et clique « Appliquer la réponse ».")

    def _copier_phrase(self):
        texte = self.txt_phrase.get("1.0", "end").strip()
        if texte:
            self.clipboard_clear()
            self.clipboard_append(texte)
            self.log("Phrase copiée dans le presse-papiers.")

    def _appliquer_reponse(self):
        texte = self.txt_phrase.get("1.0", "end")
        globaux, pistes = appliquer_reponse(texte)
        if not globaux and not pistes:
            messagebox.showwarning("Rien à appliquer",
                                   "Aucune ligne au format ARTISTE: / ALBUM: / "
                                   "PISTE n TITRE: trouvée dans la zone de texte.")
            return
        if globaux.get("artiste"):
            self.var_artiste.set(globaux["artiste"])
        if globaux.get("album"):
            self.var_album.set(globaux["album"])
        if globaux.get("annee"):
            self.var_annee.set(globaux["annee"])
        for idx, champs in pistes.items():
            if idx in self.entrees_pistes:
                if champs.get("titre") and "titre" in self.entrees_pistes[idx]:
                    e = self.entrees_pistes[idx]["titre"]
                    e.delete(0, "end")
                    e.insert(0, champs["titre"])
                if champs.get("numero") and "numero" in self.entrees_pistes[idx]:
                    e = self.entrees_pistes[idx]["numero"]
                    e.delete(0, "end")
                    e.insert(0, champs["numero"])
        self.log(f"Réponse appliquée : {len(globaux)} champ(s) globaux, "
                 f"{len(pistes)} piste(s). Vérifie les champs, puis Importer.")

    # ---------- actions ----------
    def _valeurs_piste(self, i, rep):
        titre = rep.get("titre")
        numero = numero_piste(rep, i + 1)
        if i in self.entrees_pistes:
            if "titre" in self.entrees_pistes[i]:
                titre = self.entrees_pistes[i]["titre"].get().strip() or titre
            if "numero" in self.entrees_pistes[i]:
                try:
                    numero = int(self.entrees_pistes[i]["numero"].get().strip())
                except ValueError:
                    pass
        return titre, numero

    def _importer(self):
        racine = self.var_dest.get().strip()
        if not racine or not Path(racine).is_dir():
            messagebox.showerror("Destination invalide",
                                 f"Dossier introuvable : {racine}\n"
                                 "Vérifie que le NAS est accessible (lecteur réseau monté ?).")
            return
        artiste = self.var_artiste.get().strip()
        album = self.var_album.get().strip()
        annee = self.var_annee.get().strip()
        if not artiste or not album:
            messagebox.showerror("Métadonnées incomplètes",
                                 "Il faut au minimum l'artiste et l'album "
                                 "(panneau Métadonnées) pour ranger les fichiers.")
            return
        alertes = [r for r in self.rapports if r.get("probleme") or r.get("alertes")]
        if alertes and not messagebox.askyesno(
                "Alertes", f"{len(alertes)} piste(s) avec alerte. Importer quand même ?"):
            return
        dossier = Path(racine) / nettoyer_dossier(artiste) / nettoyer_dossier(album)
        dossier.mkdir(parents=True, exist_ok=True)
        for i, rep in enumerate(self.rapports):
            if rep.get("probleme"):
                self.log(f"Ignoré : {rep['fichier'].name} ({rep['probleme']})")
                continue
            titre, numero = self._valeurs_piste(i, rep)
            if not titre:
                self.log(f"Ignoré : {rep['fichier'].name} (titre toujours manquant)")
                continue
            nom = f"{nettoyer_fichier(titre)} - {nettoyer_fichier(artiste)}{rep['fichier'].suffix.lower()}"
            dest = dossier / nom
            if dest.exists() and dest.stat().st_size == rep["fichier"].stat().st_size:
                self.log(f"Déjà présent : {nom}")
                continue
            tags_ecrits = ecrire_et_copier(rep, dest, artiste, album, annee, titre, numero)
            self.log(f"Copié : {nom}" + (" (tags écrits)" if tags_ecrits else ""))
        if self.pochette:
            shutil.copy2(self.pochette, dossier / "cover.jpg")
            self.log("Pochette copiée (cover.jpg).")
        self.log(f"Import terminé dans : {dossier}")
        self.btn_scan.config(state="normal")
        messagebox.showinfo("Import terminé", f"Album copié dans :\n{dossier}\n\n"
                                              "Tu peux lancer le scan Plex.")

    def _scan(self):
        cle = simpledialog.askstring("Clé MCP", "Clé MCP (MCP_API_KEY) — jamais enregistrée :",
                                     show="•")
        if not cle:
            return
        self.log("Scan Plex demandé…")
        try:
            reponse = lancer_scan_plex(cle.strip())
            self.log(f"Réponse du MCP : {reponse}")
        except Exception as e:
            self.log(f"Scan impossible ({e}). Les fichiers sont en place : "
                     "un scan manuel depuis Plex les indexera.")

    def _supprimer_zip(self):
        if self.zip_path and messagebox.askyesno(
                "Supprimer le zip", f"Supprimer définitivement :\n{self.zip_path} ?"):
            self.zip_path.unlink()
            self.log(f"Zip supprimé : {self.zip_path.name}")
            self.btn_suppr.config(state="disabled")


def main():
    if shutil.which("ffprobe") is None or shutil.which("ffmpeg") is None:
        racine = tk.Tk()
        racine.withdraw()
        messagebox.showerror("ffmpeg manquant",
                             "Installe ffmpeg avec :\nwinget install Gyan.FFmpeg\npuis relance.")
        return
    racine = TkinterDnD.Tk() if DND_DISPONIBLE else tk.Tk()
    racine.title("Import album → Plex")
    racine.geometry("860x760")
    app = Application(racine)
    if len(sys.argv) > 1 and Path(sys.argv[1]).suffix.lower() == ".zip":
        app._charger(Path(sys.argv[1]))
    racine.mainloop()


if __name__ == "__main__":
    main()
