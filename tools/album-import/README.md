# Import d'album vers Plex (Windows, avec interface)

Petit outil Windows pour importer un album téléchargé (fichier `.zip`)
dans une bibliothèque musicale Plex, avec les mêmes contrôles qu'un
import soigné manuel :

- dézippage protégé (aucun exécutable, aucun chemin qui sort du dossier) ;
- vérification de chaque fichier audio avec `ffprobe` / `ffmpeg` :
  codec réel (un `.flac` doit être du FLAC), décodage complet sans
  erreur, fréquence / profondeur de bits, durée — **alerte si une piste
  fait moins de 60 s** (probable extrait / preview de 30 s) ;
- lecture des tags (artiste, album, année, titres, numéros) ;
- **métadonnées manquantes** : si l'album ou une piste ne peuvent pas
  être identifiés depuis le zip (cas typique : une chanson seule sans
  tags), l'interface demande les champs manquants et peut générer une
  « phrase » toute prête à envoyer à ton assistant IA ; colle sa
  réponse (format `ARTISTE: …`, `ALBUM: …`, `PISTE 1 TITRE: …`) et les
  champs se remplissent automatiquement. Les valeurs sont écrites dans
  les tags des fichiers importés ;
- copie rangée comme la bibliothèque : `Artiste/Album/Titre - Artiste.flac`
  (+ `cover.jpg` si présente dans le zip) ;
- scan de la bibliothèque via le serveur MCP Plex (bouton dédié, clé
  demandée au clavier, jamais enregistrée).

## Prérequis

- Python 3 : https://www.python.org/downloads/ (cocher « Add to PATH »)
- ffmpeg + ffprobe : `winget install Gyan.FFmpeg`
- Glisser-déposer (optionnel) : `pip install tkinterdnd2`
  (sans lui, le bouton « Choisir un zip… » fait le même travail)

## Réglages

En haut de `import_album_plex_gui.py` :

- `RACINE_MUSIQUE_NAS` : chemin du dossier musique vu depuis Windows
  (lettre de lecteur réseau ou chemin UNC) — modifiable aussi dans la
  fenêtre ;
- `URL_MCP_PLEX` : l'adresse de ton serveur MCP Plex (pour le scan) ;
- `CLE_BIBLIOTHEQUE_MUSIQUE` : la clé de ta bibliothèque Musique dans Plex.

## Utilisation

Double-clique sur `import_album_plex_gui.bat` (ou glisse un `.zip`
dessus), puis suis les étapes dans la fenêtre : analyse → métadonnées
si besoin → Importer → Scan.
