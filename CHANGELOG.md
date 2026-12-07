# Changelog — GeoSync Studio

Toutes les évolutions notables de **GeoSync Studio** sont documentées dans ce fichier.

---

## [1.0.1] — 2026-12-07

### Corrigé
- **Conformité Qt6 stricte (QGIS 4) :** migration des derniers enums plats (`QgsVectorFileWriter.ActionOnExistingFile`, `QgsVectorFileWriter.WriterError`, `QgsVectorLayerExporter.ExportError`, `Qgis.MessageLevel`) vers leur forme scopée Qt6.
- **Durcissement sécurité (Bandit 0 alerte) :** remplacement des empreintes SHA-1 non sécuritaires par SHA-256, requêtes PostGIS statiques sans f-string, protection XML contre DTD/entités sur les SLD, échappement HTML/SVG natif, liaison réseau sans constante `0.0.0.0`, validation stricte d'URL locale pour `cloudflared` et journalisation explicite des exceptions récupérées.
- **Métadonnées QGIS :** description et résumé rédigés en anglais dans `metadata.txt` et `plugins.xml` pour la validation sur `plugins.qgis.org`.

---

## [1.0.0] — 2026-12-07

### Ajouté
- **Carte WebGIS interactive MapLibre GL JS (Étape 4) :**
  - Panneau couches avec compteurs d'entités, légende repliable sur styles multi-classes, curseurs d'opacité et **réordonnancement des couches par glisser-déposer ou flèches ↑/↓**.
  - Barre d'outils complète : recherche attributaire instantanée, mesure distance & surface, popups multi-objets, géolocalisation, échelle, coordonnées et 7 fonds de carte sans clé API.
  - Mention copyright `© GeoSync Studio` et lien `En savoir plus ↗` vers la documentation GitHub ; bouton **À propos (`?`)** intégré dans le panneau QGIS et le menu **Internet → GeoSync Studio**.
- **Hébergement Cloudflare Pages 24h/24 sans GeoServer :**
  - Déploiement Direct Upload HTTPS avec hachage **BLAKE3** et envoi incrémental des seuls fichiers modifiés.
  - Compression GZIP déterministe et **découpage automatique (`<= 22 Mo`)** des couches GeoJSON dépassant la limite gratuite Cloudflare Pages (`25 Mo`).
  - Auto-synchronisation optionnelle en arrière-plan après modification dans QGIS, plus export `.zip` autonome compatible `file://`.
- **Aperçu local & Wi-Fi multi-appareils :**
  - Serveur HTTP threadé avec proxy CORS GeoServer WMS/WFS, **QR Code SVG intégré** sans dépendance externe, tunnel HTTPS optionnel (`cloudflared`) et actualisation en direct via **SSE (`/events`)** (rafraîchissement WMS in-situ ou rechargement auto).
- **Publication GeoServer & GeoNode (Étapes 1 à 3) :**
  - Mode **PostGIS direct** (auto-détection QGIS + `QgsAuthManager`) et **GeoPackage automatique** non destructif.
  - Pré-vérification intelligente du projet (SCR, noms, doublons, géométries, connectivité) avec actions correctives en 1 clic.
  - Export **SLD 1.1 haute fidélité** avec résolution et embarquement ZIP des SVG paramétriques, étiquettes/halos, opacité, **Layer Groups**, diff SHA-256 (`Ctrl+Alt+S`), **Sync Auto**, purge GeoWebCache et rollback 5 versions.
  - Connecteur **GeoNode (API v2)** optionnel.
- **Écosystème & Qualité :**
  - Support complet **QGIS 3.28 → 4.x**, compatibilité **Qt5 / Qt6**, rendu **ClearType (`Segoe UI`)** sous Windows, interface bilingue **FR / EN**, profils d'équipe `.geosync.json` sans secrets, pipeline **GitHub Actions CI** et suite de **48 tests automatisés**.
