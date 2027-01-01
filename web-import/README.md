# Import d'album ou de chanson vers Plex — version web

La même chose que l'outil Windows de `tools/album-import`, mais hébergée
sur le NAS et utilisée depuis un navigateur (PC ou téléphone) :

1. dépose un `.zip` d'album sur la page, ou un fichier audio seul
   (une chanson : FLAC, MP3, M4A, Opus…) ;
2. l'appli vérifie chaque fichier (vrai format lossless, décodage
   complet, durées — alerte si une piste fait moins de 60 s), lit les
   tags et demande les métadonnées manquantes (avec la « phrase pour
   ton assistant IA », comme l'outil Windows) ;
3. copie rangée `Artiste/Album/Titre - Artiste.flac` (+ `cover.jpg` :
   celui du zip, ou la pochette intégrée aux tags de la chanson),
   tags complétés écrits dans les fichiers ;
4. paroles cherchées sur LRCLIB (base libre, sans clé) et écrites à
   côté de chaque piste : `.lrc` si synchronisées (karaoké dans
   Plexamp), `.txt` si texte seul — jamais d'écrasement de l'existant,
   et aucun rapprochement approximatif (titre + durée vérifiés) ;
5. scan de la bibliothèque Musique via le serveur MCP Plex.

La page `/paroles` montre combien de pistes de la bibliothèque ont
leurs paroles et permet de lancer un rattrapage complet (les imports,
eux, les cherchent automatiquement au fil de l'eau).

## Déploiement (exemple Docker Compose)

```yaml
services:
  plex-import:
    build: https://github.com/<ton-compte>/plex-manager.git#main:web-import
    container_name: plex-import
    environment:
      - MCP_URL=http://192.168.1.X:10460/mcp
      - MCP_API_KEY=${MCP_API_KEY}   # secret de la stack (même clé que le MCP)
      - LIBRARY_KEY=3
    volumes:
      - /chemin/de/ta/musique:/musics
      - /chemin/des/donnees:/data
    ports:
      - "192.168.1.X:10461:10461"
      - "100.X.X.X:10461:10461"
    restart: unless-stopped
```

⚠️ L'appli écrit dans la bibliothèque et n'a pas d'authentification
propre : la publier uniquement sur le réseau local / Tailscale, ou
derrière un reverse-proxy authentifiant (Cloudflare Access…).

Prérequis image : Python 3.12, ffmpeg/ffprobe (inclus dans le Dockerfile).
