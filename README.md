<div align="center">

<img src="qgis_plugin/geosync_studio/resources/icon.svg" alt="Logo GeoSync Studio" width="72" height="72" />

# GeoSync Studio v1.0.2

**Publication de projets QGIS vers GeoServer et GeoNode, avec diffusion de cartes WebGIS MapLibre GL JS 24h/24.**

[![Version](https://img.shields.io/badge/version-1.0.2-2563EB?style=flat-square)](https://github.com/thiamgeo/geosync-studio/releases)
[![QGIS Plugin Repository](https://img.shields.io/badge/QGIS%20Plugins-GeoSync%20Studio-589632?style=flat-square&logo=qgis&logoColor=white)](https://plugins.qgis.org/plugins/geosync_studio/)
[![QGIS](https://img.shields.io/badge/QGIS-3.28%20%E2%86%92%204.x-589632?style=flat-square)](https://qgis.org/)
[![Qt](https://img.shields.io/badge/Qt5%20%2F%20Qt6-Compatible-41CD52?style=flat-square)](https://github.com/thiamgeo/geosync-studio)
[![Langues](https://img.shields.io/badge/i18n-FR%20%7C%20EN-0EA5E9?style=flat-square)](qgis_plugin/geosync_studio/i18n/__init__.py)
[![CI](https://github.com/thiamgeo/geosync-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/thiamgeo/geosync-studio/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg?style=flat-square)](LICENSE)

[Documentation complète](https://thiamgeo.github.io/geosync-studio/) · [Installation QGIS](#installation-dans-qgis) · [Workflow en 4 étapes](#workflow-en-4-étapes) · [Développement & Tests](#développement-et-tests)

</div>

---

**GeoSync Studio** est une extension QGIS open-source associée à un moteur Python autonome (`geosync_core`). Elle simplifie le passage entre le bureau SIG sous **QGIS** et le web géospatial (**GeoServer**, **GeoNode API v2**, **Cloudflare Pages 24h/24** et **Aperçu Wi-Fi local**).

- **Site de documentation officiel :** https://thiamgeo.github.io/geosync-studio/
- **Catalogue officiel des extensions QGIS :** https://plugins.qgis.org/plugins/geosync_studio/

<p align="center">
  <img src="docs/screenshots/qgis_workspace.png" alt="QGIS avec le panneau GeoSync Studio sur un projet du Sénégal" width="100%" />
  <br />
  <em>Interface réelle de QGIS avec GeoSync Studio ancré à droite sur un projet multi-sources (PostGIS et fichiers locaux).</em>
</p>

<p align="center">
  <img src="docs/screenshots/webgis_maplibre_viewer.png" alt="Visionneuse WebGIS MapLibre GL JS générée par GeoSync Studio" width="100%" />
  <br />
  <em>Carte WebGIS MapLibre GL JS générée : légende interactive, réorganisation des couches par glisser-déposer, curseurs d'opacité, recherche attributaire et outils de mesure.</em>
</p>

---

## Points forts

| Capacité | Description |
| :--- | :--- |
| **Assistant guidé en 4 étapes** | Interface claire (*Connexion -> Couches -> Publier -> WebGIS*) bilingue automatique FR / EN selon la locale QGIS. |
| **Protection non destructive** | Préserve systématiquement les autres couches et entrepôts déjà présents dans le workspace GeoServer cible. |
| **PostGIS direct ou GeoPackage auto** | Auto-détecte les couches PostgreSQL du projet QGIS (`QgsAuthManager`) ou exporte automatiquement en GeoPackage sans configuration. |
| **Symbologie SLD 1.1 haute fidélité** | Préserve symboles, classes, opacité, étiquettes/halos et embarque les SVG paramétriques en ZIP. |
| **Live Sync et Rollback (< 1s)** | Diff SHA-256 pour ne pousser que les styles modifiés, purge automatique GeoWebCache (GWC) et historique restaurable sur 5 versions. |
| **Cloudflare Pages 24h/24** | Déploiement HTTPS gratuit sans GeoServer requis, avec compression GZIP et découpage automatique sous 22 Mo pour les couches volumineuses, plus export hors-ligne `.zip`. [Guide Token API Cloudflare](https://thiamgeo.github.io/geosync-studio/#cloudflare-token). |
| **Aperçu local Wi-Fi et SSE** | Serveur HTTP multi-appareils avec proxy GeoServer sans CORS, rechargement temps réel SSE et QR Code SVG intégré. |
| **Connecteur GeoNode (API v2)** | Publication directe des données, styles SLD et résumés vers un portail GeoNode. |

---

## Installation dans QGIS

**GeoSync Studio** est disponible directement dans le [catalogue officiel des extensions QGIS](https://plugins.qgis.org/plugins/geosync_studio/) (aucun dépôt externe ni fichier ZIP requis) :

1. Dans QGIS, ouvrez **Extensions -> Installer/Gérer les extensions...**.
2. Dans l'onglet **Toutes**, recherchez **`GeoSync Studio`** (ou `geosync`).
3. Sélectionnez **GeoSync Studio** puis cliquez sur **Installer l'extension**.

<table>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/install_step1_menu.png" alt="Ouvrir Installer/Gérer les extensions dans QGIS" width="100%" /></p>
      <p><strong>1.</strong> Ouvrir <em>Extensions -> Installer/Gérer les extensions</em>.</p>
    </td>
  </tr>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/install_step2_search_install.png" alt="Rechercher GeoSync Studio dans Toutes et installer" width="100%" /></p>
      <p><strong>2.</strong> Ouvrir l'onglet <em>Toutes</em>, rechercher <code>geosync</code>, sélectionner <em>GeoSync Studio</em> et cliquer sur <em>Installer l'extension</em>.</p>
    </td>
  </tr>
</table>

---

## Workflow en 4 étapes

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">1. Connexion unifiée</h4>
      <p align="center"><img src="docs/screenshots/step1_connexion.png" alt="Étape 1 : Connexion GeoServer et PostGIS" width="340" /></p>
      <p>Configuration GeoServer (identifiants protégés, création de workspace) et choix entre GeoPackage automatique ou PostGIS direct avec auto-détection des couches actives.</p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">2. Couches et Santé du projet</h4>
      <p align="center"><img src="docs/screenshots/step2_couches.png" alt="Étape 2 : Couches et diagnostic" width="340" /></p>
      <p>Tableau filtrable en temps réel, renommage direct par double-clic sur le nom publié et audit préalable (SCR, doublons, géométries, connectivité) avec corrections assistées.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">3. Publication, Live Sync et GeoNode</h4>
      <p align="center"><img src="docs/screenshots/step3_publication.png" alt="Étape 3 : Publication et Live Sync" width="340" /></p>
      <p>Publication non destructive avec styles SLD 1.1 + SVG, création de Layer Group dans l'ordre QGIS, actualisation différentielle (<code>Ctrl+Alt+S</code>), Sync Auto et connecteur GeoNode API v2.</p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">4. Carte WebGIS et Partage</h4>
      <p align="center"><img src="docs/screenshots/step4_webgis.png" alt="Étape 4 : WebGIS et Cloudflare Pages" width="340" /></p>
      <p>Déploiement 24h/24 sur Cloudflare Pages (avec auto-synchronisation et export hors-ligne <code>.zip</code>) ou aperçu local Wi-Fi temps réel avec QR Code pour smartphone.</p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/geoserver_preview.png" alt="Rendu WMS réel dans GeoServer OpenLayers" width="88%" />
  <br />
  <em>Exemple de rendu WMS dans GeoServer OpenLayers d'un Layer Group publié depuis QGIS par GeoSync Studio.</em>
</p>

---

## Profils d'équipe (`.geosync.json`)

Le bouton **Profil** dans l'en-tête permet d'exporter ou d'importer la configuration complète d'un projet (GeoServer, workspace, couches, paramètres WebGIS) entre postes ou collègues **sans jamais enregistrer ni exposer aucun mot de passe ou jeton API**.

---

## Développement et tests

```powershell
# Lier le plugin en développement dans le profil QGIS actif (Windows)
powershell -ExecutionPolicy Bypass -File scripts\deploy_dev.ps1

# Vérification syntaxique stricte
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -W error::SyntaxWarning -m compileall -q geosync_core qgis_plugin

# Suite complète (moteur Python + intégration PyQGIS)
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -m unittest discover -s tests -v

# Empaquetage et validation du ZIP utilisateur autonome
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" scripts\package_plugin.py
```

---

## Auteur et Licence

- **Documentation complète :** https://thiamgeo.github.io/geosync-studio/
- **Catalogue officiel QGIS :** https://plugins.qgis.org/plugins/geosync_studio/
- **Historique des versions :** [CHANGELOG.md](CHANGELOG.md)
- **Contribuer :** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Auteur :** Cheikh THIAM ([thiam.cheikhh01@gmail.com](mailto:thiam.cheikhh01@gmail.com))
- **Licence :** GNU GPL v3 — voir [LICENSE](LICENSE).
