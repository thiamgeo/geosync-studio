<div align="center">

<img src="qgis_plugin/geosync_studio/resources/icon.svg" alt="Logo GeoSync Studio" width="76" height="76" />

# GeoSync Studio v1.0.0

**Publiez vos projets QGIS vers GeoServer & GeoNode en quelques clics et partagez des cartes WebGIS MapLibre GL JS 24h/24.**

[![Version](https://img.shields.io/badge/version-1.0.0-2563EB?style=flat-square)](https://github.com/thiamsciencess/geosync-studio/releases)
[![QGIS](https://img.shields.io/badge/QGIS-3.28%20%E2%86%92%204.x-589632?style=flat-square&logo=qgis&logoColor=white)](https://qgis.org/)
[![Qt](https://img.shields.io/badge/Qt5%20%2F%20Qt6-Compatible-41CD52?style=flat-square)](https://github.com/thiamsciencess/geosync-studio)
[![Langues](https://img.shields.io/badge/i18n-FR%20%7C%20EN-0EA5E9?style=flat-square)](qgis_plugin/geosync_studio/i18n/__init__.py)
[![CI](https://github.com/thiamsciencess/geosync-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/thiamsciencess/geosync-studio/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg?style=flat-square)](LICENSE)

[Installation QGIS](#-installation-dans-qgis-utilisateurs) · [Comment ça marche ?](#-comment-ça-marche-en-4-étapes) · [Fonctionnalités WebGIS](#-carte-webgis-interactive-maplibre-gl-js) · [Développement & Tests](#-développement--tests)

</div>

---

**GeoSync Studio** est une extension QGIS open-source accompagnée d'un moteur Python autonome (`geosync_core`). Elle supprime la friction entre la cartographie bureautique sous **QGIS** et la diffusion web (**GeoServer**, **GeoNode API v2**, **Cloudflare Pages 24h/24** ou **Aperçu Wi-Fi local**).

<p align="center">
  <img src="docs/screenshots/webgis_maplibre_viewer.png" alt="Aperçu de la carte WebGIS MapLibre GL JS générée par GeoSync Studio" width="100%" />
  <br />
  <em>Carte WebGIS MapLibre GL JS générée par GeoSync Studio : légende interactive, réordonnancement des couches par glisser-déposer, opacité temps réel, recherche attributaire, mesures distance/surface et fonds sans clé API.</em>
</p>

---

## ✨ Pourquoi GeoSync Studio ?

| Fonctionnalité | Ce que fait GeoSync Studio pour vous |
| :--- | :--- |
| **Workflow guidé en 4 étapes** | Panneau clair (*Connexion → Couches → Publier → WebGIS*) adapté aux débutants comme aux équipes SIG avancées. |
| **Protection non destructive** | Ne supprime ni n'écrase jamais les couches d'autres projets déjà présentes dans un workspace GeoServer. |
| **PostGIS direct ou GeoPackage auto** | Auto-détecte les couches PostgreSQL/PostGIS de QGIS (avec réutilisation des identifiants `QgsAuthManager`) ou exporte automatiquement en GeoPackage sans configuration. |
| **Symbologie SLD 1.1 haute fidélité** | Préserve symboles, catégories, graduations, opacité globale, étiquettes/halos et embarque les **icônes SVG paramétriques** (`param(fill)`/`param(outline)`) dans une archive style ZIP. |
| **Live Sync & Rollback (< 1s)** | Compare l'empreinte SHA-256 des styles, met à jour uniquement ce qui a changé, purge automatiquement **GeoWebCache (GWC)** et conserve un historique de **5 versions** restaurables en 1 clic. |
| **WebGIS 24h/24 sans serveur** | Déploie vos cartes vers **Cloudflare Pages** (gratuit, HTTPS permanent) avec compression **GZIP + découpage automatique** (`<= 22 Mo` par fichier) pour les grosses couches, et export hors-ligne `.zip`. |
| **Aperçu Wi-Fi & QR Code** | Lance un serveur HTTP multi-appareils (PC, Mac, smartphone sur le même Wi-Fi) avec proxy WMS/WFS sans CORS, rechargement **SSE** en direct à chaque modif QGIS et QR Code SVG intégré. |
| **Profils d'équipe & Bilingue FR/EN** | Export/import de configuration en `.geosync.json` (zéro mot de passe ni token stocké) et traduction automatique selon la langue QGIS. |

---

## 🚀 Installation dans QGIS (utilisateurs)

1. Téléchargez le fichier **`geosync_studio.zip`** depuis la page officielle des [**Releases GitHub v1.0.0**](https://github.com/thiamsciencess/geosync-studio/releases/latest). *(Ne téléchargez pas le ZIP brut "Source code" de GitHub : utilisez bien `geosync_studio.zip` joint à la Release.)*
2. Ouvrez **QGIS** (3.28 ou supérieur, compatibilité QGIS 4 / Qt6 incluse).
3. Allez dans le menu **Extensions → Installer/Gérer les extensions… → Installer depuis un ZIP**.
4. Sélectionnez `geosync_studio.zip`, puis cliquez sur **Installer l'extension**.
5. Ouvrez l'assistant depuis le menu **Internet → GeoSync Studio → GeoSync Studio** ou l'icône dans la barre d'outils.

---

## 🧭 Comment ça marche en 4 étapes

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">1. Connexion unifiée</h4>
      <p align="center"><img src="docs/screenshots/step1_connexion.png" alt="Étape 1 : Connexion GeoServer et Source de données" width="340" /></p>
      <ul>
        <li>Renseignez l'URL, l'utilisateur et le mot de passe GeoServer (bouton afficher/masquer inclus).</li>
        <li>Choisissez ou créez un <strong>Workspace</strong> cible avec protection non destructive active.</li>
        <li>Sélectionnez <strong>GeoPackage automatique</strong> (zéro config) ou <strong>PostGIS direct</strong> (détection des connexions QGIS).</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">2. Couches &amp; Santé du projet</h4>
      <p align="center"><img src="docs/screenshots/step2_couches.png" alt="Étape 2 : Sélection des couches et diagnostic" width="340" /></p>
      <ul>
        <li>Filtrez en temps réel vos couches vecteurs/rasters avec icônes de géométrie et renommez le <em>Nom publié</em> par double-clic.</li>
        <li>Cliquez sur <strong>Vérifier</strong> pour auditer SCR manquants, doublons, noms spéciaux, couches vides et connectivité avec correctifs en 1 clic.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">3. Publication &amp; Live Sync</h4>
      <p align="center"><img src="docs/screenshots/step3_publication.png" alt="Étape 3 : Publication GeoServer, Live Sync et GeoNode" width="340" /></p>
      <ul>
        <li>Publiez données + styles <strong>SLD 1.1</strong> + icônes SVG + <strong>Layer Group</strong> respectant l'ordre QGIS.</li>
        <li><strong>Actualiser (<code>Ctrl+Alt+S</code>)</strong> ou <strong>Sync Auto</strong> ne pousse que les styles modifiés en moins d'une seconde.</li>
        <li>Historique SLD 5 versions avec <strong>Rollback</strong> instantané et connecteur optionnel <strong>GeoNode API v2</strong>.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">4. Carte WebGIS &amp; Partage</h4>
      <p align="center"><img src="docs/screenshots/step4_webgis.png" alt="Étape 4 : Déploiement Cloudflare 24h/24 et Aperçu Wi-Fi" width="340" /></p>
      <ul>
        <li><strong>Publier en ligne (24h/24) :</strong> hébergement HTTPS gratuit sur Cloudflare Pages (même PC éteint) avec auto-actualisation optionnelle et export <code>.zip</code> hors-ligne.</li>
        <li><strong>Aperçu local (Wi-Fi) :</strong> carte instantanée (GeoServer WMS ou autonome) accessible sur PC et smartphone via QR Code, synchronisée en direct via SSE.</li>
      </ul>
    </td>
  </tr>
</table>

---

## 🗺 Carte WebGIS interactive MapLibre GL JS

La carte générée fonctionne aussi bien en ligne (`https://<projet>.pages.dev`), sur votre réseau local (`http://<IP-WiFi>:8765`), que directement hors-ligne après décompression d'un export `.zip` :

- **Gestion avancée des couches :** cases à cocher, compteurs d'entités, curseurs d'opacité par couche, zoom rapide sur l'emprise d'une couche, **réorganisation verticale par glisser-déposer ou boutons ↑/↓**.
- **Outils cartographiques intégrés :**
  - Recherche instantanée d'objets et d'attributs (desktop et mobile).
  - Mesure interactive de **distance** (polyligne) et de **surface** (polygone).
  - Popups d'information multi-couches au clic.
  - Géolocalisation GPS, barre d'échelle métrique, coordonnées + niveau de zoom.
- **Fonds de carte sans clé API :** *OSM Standard*, *Esri Plan Rues*, *Esri Clair*, *Esri Sombre*, *Esri Topographique*, *Esri Satellite* et *Aucun fond*.
- **Optimisation gros volumes :** compression GZIP déterministe + découpage automatique des GeoJSON volumineux sous `22 Mo` pour respecter la limite Cloudflare Pages (`25 Mo` par fichier) avec déduplication BLAKE3 des fichiers inchangés.

---

## 🤝 Collaboration & Profils d'équipe (`.geosync.json`)

Depuis l'en-tête du plugin (**Profil ▾**), exportez un fichier `.geosync.json` contenant les paramètres serveur, workspace, options WebGIS et la liste des couches à partager avec vos collègues ou étudiants. **Aucun mot de passe ni jeton API n'est jamais écrit dans le fichier.**

---

## 🛠 Développement & Tests

### Architecture du projet

```text
geosync-studio/
├── geosync_core/                 # Moteur Python pur (testable sans QGIS)
│   ├── cloudflare_deployer.py    # Déploiement Direct Upload Cloudflare Pages (BLAKE3)
│   ├── diagnostics.py            # Pré-vérification intelligente du projet
│   ├── geonode_client.py         # Client REST GeoNode API v2
│   ├── geoserver_client.py       # Client REST GeoServer + purge GWC
│   ├── models.py                 # Dataclasses de configuration & rapports
│   ├── postgis_inspector.py      # Normalisation d'identifiants & erreurs PostgreSQL
│   ├── profile_io.py             # Export/import sécurisé de profils .geosync.json
│   ├── qr_generator.py           # Générateur QR Code SVG pur Python (zéro dépendance)
│   ├── style_engine.py           # Préparation SLD 1.1, SVG paramétriques & historique
│   ├── sync_manager.py           # Orchestrateur de publication & Live Sync SHA-256
│   ├── webgis_builder.py         # Générateur WebGIS MapLibre GL JS + GZIP/sharding
│   └── webgis_server.py          # Serveur HTTP local multi-thread + proxy GeoServer + SSE
├── qgis_plugin/geosync_studio/   # Interface PyQGIS (Qt5 / Qt6, bilingue FR / EN)
│   ├── ui/                       # Onglets 1..4, panneau principal, styles ClearType
│   ├── i18n/                     # Traductions FR / EN
│   ├── live_sync.py              # Écouteur temps réel anti-rebond des signaux QGIS
│   ├── plugin.py                 # Menus, barre d'outils & raccourci Ctrl+Alt+S
│   └── qgis_adapter.py           # Passerelle PyQGIS <-> geosync_core
├── scripts/
│   ├── deploy_dev.ps1            # Liaison en développement dans le profil QGIS
│   └── package_plugin.py         # Construction & validation de dist/geosync_studio.zip
├── tests/                        # Suite complète de tests unitaires & intégration PyQGIS
└── .github/workflows/ci.yml      # Intégration continue GitHub Actions
```

### Déploiement développeur & empaquetage

```powershell
# Lier le plugin dans votre profil QGIS actif (jonction NTFS Windows)
powershell -ExecutionPolicy Bypass -File scripts\deploy_dev.ps1

# Construire et valider l'archive autonome installable dans QGIS
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" scripts\package_plugin.py
```

### Exécuter les tests

```powershell
# Vérification syntaxique stricte
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -W error::SyntaxWarning -m compileall -q geosync_core qgis_plugin

# Suite complète (moteur Python + intégration PyQGIS complète)
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -m unittest discover -s tests -v

# Suite moteur Python pur uniquement (sans QGIS)
python -m unittest tests.test_cloudflare_deployer tests.test_diagnostics tests.test_geonode_client tests.test_geoserver_client tests.test_postgis_inspector tests.test_profile_io tests.test_qr_generator tests.test_style_engine tests.test_sync_manager tests.test_webgis_builder tests.test_webgis_server -v
```

---

## 📄 Historique, Contribution & Licence

- Historique complet des versions : [CHANGELOG.md](CHANGELOG.md)
- Guide de contribution & signalement de bugs : [CONTRIBUTING.md](CONTRIBUTING.md)
- **Auteur :** Cheikh THIAM ([thiam.cheikhh01@gmail.com](mailto:thiam.cheikhh01@gmail.com))
- **Licence :** GNU General Public License v3.0 — voir [LICENSE](LICENSE).
