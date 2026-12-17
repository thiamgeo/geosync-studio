# Changelog — GeoSync Studio

Toutes les évolutions notables de **GeoSync Studio** sont documentées dans ce fichier.

---

## [1.0.4] — 2026-12-17

### Ajouté
- **Double moteur WebGIS (MapLibre GL JS & Leaflet Canvas) :** sélection directe du moteur cartographique et personnalisation sans code (4 thèmes visuels, couleurs d'accent, polices confort, popups ou panneau inspecteur latéral, bascules 3D / sombre / plein écran, fiche Info projet enrichie avec auteur et projection).
- **Mise en page cartographique PNG haute résolution (`2480 × 1754`) :** planche diptyque type atlas sans chevauchement (bandeau titre, carte principale 100 % dégagée avec coordonnées sur les 4 bords, colonne latérale droite alignée bord à bord avec rose des vents à 4 pointes, grande légende hiérarchisée par couche avec titres en gras et symbologies indentées, échelle métrique, auteur et projection) + cadrage automatique *Zoom to Layer*.
- **Panneaux WebGIS redimensionnables à la souris :** poignée verticale sur le panneau *Couches & Légende* (défaut `380 px`), poignée horizontale et bouton Agrandir/Réduire sur la *Table attributaire*.
- **Barres de progression en pourcentage :** suivi en temps réel lors de l'export WebGIS en archive ZIP hors-ligne et du démarrage de l'aperçu local / Wi-Fi.

### Corrigé & Amélioré
- **Performance & étiquettes Leaflet :** passage au rendu Canvas haute vitesse (`preferCanvas: true`) et étiquettes QGIS fidèles avec halo et anti-chevauchement sans infobulles rectangulaires.
- **Interface du plugin QGIS :** typographie agrandie plus lisible, restauration de la palette bleue vibrante d'origine et responsivité tablette/mobile WebGIS complétée.

---

## [1.0.3] — 2026-12-13

### Ajouté
- **Publication GeoNode API v2 asynchrone (`QThread`) :** barre de progression en pourcentage en temps réel (export local, envoi, traitement serveur, style SLD) sans bloquer l'interface de QGIS.
- **Notification de mise à jour intégrée :** bannière discrète dans le panneau lorsqu'une nouvelle version est publiée, avec bouton direct vers le gestionnaire d'extensions QGIS.
- **Rendu WebGIS multi-passes pour lignes catégorisées :** prise en charge des doubles bordures sur les couches linéaires multi-classes.

### Corrigé
- **Symbologie `Routes` / `GeometryGenerator` (WebGIS, GeoServer et GeoNode) :** résolution insensible à la casse/aux accents des champs (`FONCTION` -> `fonction`), extraction du `subSymbol` des couches `GeometryGenerator` (`Digues`), repli SLD via couche mémoire temporaire et envoi SLD en 2 étapes (`resource_style_upload`, MIME `application/xml`) après import GeoPackage dans GeoNode 4.
- **Prévisualisation GeoServer WMS :** alignement automatique des `<ogc:PropertyName>` SLD sur les colonnes réelles publiées et test `GetMap` post-publication avec repli sur `generic` si GeoServer rejette le style.
- **Connexions PostGIS QGIS :** enregistrement automatique de la base testée en `QSettings` pur sans appel à `browserModel.reload()`, éliminant le crash `0xc0000374` sous Windows.
- **Documentation mobile :** correction du débordement des captures et tableaux sur smartphone avec visionneuse plein écran au clic/tap.

---

## [1.0.2] — 2026-12-09

### Ajouté & Corrigé
- Symbologie WebGIS fidèle QGIS (motifs natifs, marqueurs HiDPI, styles par règles et thèmes de carte), normalisation SLD des hachures/motifs GeoServer, aperçu HTTP Wi-Fi exact et documentation ReadTheDocs sans emojis.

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
