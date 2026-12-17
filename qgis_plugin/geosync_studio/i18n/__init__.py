"""Automatic QGIS-locale localization helper (FR for French QGIS, EN otherwise)."""

from __future__ import annotations

import logging

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QSettings

_logger = logging.getLogger(__name__)
_LANG_OVERRIDE: str | None = None

_TRANSLATIONS_EN: dict[str, str] = {
    # Shared UI controls
    "Non testé": "Not tested",
    "Aide ▾": "Help ▾",
    "Masquer ▴": "Hide ▴",
    "Masquer aide": "Hide help",
    "Afficher aide": "Show help",
    "Afficher ▸": "Show ▸",
    "Masquer ▾": "Hide ▾",
    "Utilisateur": "Username",
    "Mot de passe": "Password",
    "Erreur : {exc}": "Error: {exc}",
    "Erreur inattendue : {exc}": "Unexpected error: {exc}",
    # Plugin actions / menu
    "Ouvrir l'assistant de publication GeoSync Studio": "Open GeoSync Studio publishing assistant",
    "Actualiser vers GeoServer": "Refresh to GeoServer",
    "Mettre à jour rapidement les styles modifiés vers GeoServer": "Quickly sync modified styles to GeoServer",
    "Sync Auto (temps réel)": "Auto-Sync (real-time)",
    "Synchroniser automatiquement styles, étiquettes et ordre vers GeoServer": "Automatically sync styles, labels, and layer order to GeoServer",
    # Main dock header, stepper, footer, profiles
    "1. Connexion": "1. Connect",
    "2. Couches": "2. Layers",
    "3. Publier": "3. Publish",
    "4. WebGIS": "4. WebGIS",
    "Profil": "Profile",
    "Exporter profil (.geosync.json)": "Export profile (.geosync.json)",
    "Importer profil (.geosync.json)": "Import profile (.geosync.json)",
    "Exporter ou importer un profil d'équipe (.geosync.json, sans mot de passe)": (
        "Export or import a team profile (.geosync.json, without passwords)"
    ),
    "← Précédent": "← Previous",
    "Suivant : Couches →": "Next: Layers →",
    "Suivant : Publication →": "Next: Publish →",
    "Suivant : WebGIS →": "Next: WebGIS →",
    "Publier / Lancer WebGIS": "Publish / Launch WebGIS",
    "Suivant →": "Next →",
    "Profil exporté sans mot de passe :\n{path}": "Profile exported without passwords:\n{path}",
    "Profil d'équipe chargé avec succès (pensez à saisir vos mots de passe si besoin).": (
        "Team profile loaded successfully (please enter your passwords if needed)."
    ),
    # Step 1 — ConnectionTab
    "Étape 1 — Connexion unifiée": "Step 1 — Unified Connection",
    (
        "1. Saisissez votre serveur <b>GeoServer</b> et testez la connexion.<br/>"
        "2. Choisissez un <b>Workspace</b> existant (menu déroulant) ou créez-en un.<br/>"
        "3. Sélectionnez <b>GeoPackage auto</b> (zéro config) ou <b>PostGIS direct</b>."
    ): (
        "1. Enter your <b>GeoServer</b> URL/credentials and test the connection.<br/>"
        "2. Choose an existing <b>Workspace</b> (dropdown) or create a new one.<br/>"
        "3. Select <b>Automatic GeoPackage</b> (zero config) or <b>Direct PostGIS</b>."
    ),
    "Serveur GeoServer": "GeoServer Server",
    "Obligatoire • identifiants protégés": "Required • protected credentials",
    "URL du serveur": "Server URL",
    "admin (par défaut)": "admin (default)",
    "geoserver (par défaut)": "geoserver (default)",
    "Workspace cible": "Target Workspace",
    "Sélectionnez ou saisissez un workspace": "Select or type a workspace",
    "Choisissez un workspace existant ou saisissez un nom": "Choose an existing workspace or enter a name",
    "Rafraîchir la liste des workspaces": "Refresh workspaces list",
    "Nouveau": "New",
    "Créer un nouveau workspace dans GeoServer": "Create a new workspace in GeoServer",
    "● Protection non destructive active": "● Non-destructive protection active",
    (
        "Garantie GeoSync : seules les couches cochées sont créées ou mises à jour, "
        "sans jamais supprimer le reste du workspace."
    ): (
        "GeoSync guarantee: only checked layers are created or updated without ever deleting existing workspace layers."
    ),
    "Tester la connexion": "Test Connection",
    "Source des données": "Data Source",
    "Mode d'envoi des couches vers GeoServer": "How layers are sent to GeoServer",
    "GeoPackage automatique": "Automatic GeoPackage",
    "PostGIS direct (QGIS)": "Direct PostGIS (QGIS)",
    "Exporte et publie automatiquement vos couches vectorielles et rasters sans configuration.": (
        "Automatically exports and publishes your vector and raster layers with zero configuration."
    ),
    "Analyse des couches PostGIS...": "Inspecting PostGIS layers...",
    "Connexion PostgreSQL QGIS": "QGIS PostgreSQL Connection",
    "Choisissez parmi vos connexions PostgreSQL enregistrées dans QGIS": "Choose from your saved QGIS PostgreSQL connections",
    "Ré-analyser les connexions PostgreSQL de QGIS": "Re-scan QGIS PostgreSQL connections",
    "Paramètres ▸": "Settings ▸",
    "Tester PostGIS": "Test PostGIS",
    "Hôte": "Host",
    "Port": "Port",
    "Base": "Database",
    "Schéma": "Schema",
    "Mot de passe PostgreSQL": "PostgreSQL password",
    "Importer aussi dans PostGIS les couches locales (sinon GeoPackage)": (
        "Also import local layers into PostGIS (otherwise GeoPackage)"
    ),
    "PostGIS : prêt à tester": "PostGIS: ready to test",
    "Sélectionnez une connexion PostgreSQL enregistrée dans QGIS.": "Select a PostgreSQL connection saved in QGIS.",
    "{count} couche(s)": "{count} layer(s)",
    "<span style='color:#10B981;'>●</span> Auto-détecté dans le projet : {summary}": (
        "<span style='color:#10B981;'>●</span> Auto-detected in project: {summary}"
    ),
    "Connexion '{name}' (authcfg) — cliquez sur Tester PostGIS pour déverrouiller.": (
        "Connection '{name}' (authcfg) — click Test PostGIS to unlock."
    ),
    "Identifiants prêts pour '{db}' (tables existantes référencées sans duplication).": (
        "Credentials ready for '{db}' (existing tables referenced without duplication)."
    ),
    "URL manquante": "URL missing",
    "Connecté • GeoServer {ver} ({count} ws)": "Connected • GeoServer {ver} ({count} ws)",
    "Nouveau workspace GeoServer": "New GeoServer Workspace",
    "Nom du nouveau workspace (lettres minuscules, chiffres, _) :": (
        "New workspace name (lowercase letters, digits, _):"
    ),
    "Nom invalide": "Invalid name",
    "Veuillez saisir un nom valide.": "Please enter a valid name.",
    "Workspace '{ws}' créé": "Workspace '{ws}' created",
    "Workspace '{ws}' prêt": "Workspace '{ws}' ready",
    "Erreur GeoServer": "GeoServer Error",
    "PostGIS absent": "PostGIS missing",
    "Connecté • '{db}' ({ver} • {count} table(s))": "Connected • '{db}' ({ver} • {count} table(s))",
    "Connecté • '{db}' enregistrée dans QGIS ({ver} • {count} table(s))": (
        "Connected • '{db}' saved in QGIS ({ver} • {count} table(s))"
    ),
    # Step 2 — LayersTab
    "Étape 2 — Couches & Santé du projet": "Step 2 — Layers & Project Health",
    (
        "1. <b>Cochez</b> les couches à publier (double-cliquez sur <i>Nom publié</i> pour le renommer).<br/>"
        "2. Cliquez sur <b>Vérifier</b> pour contrôler SCR, noms, doublons et connexions."
    ): (
        "1. <b>Check</b> layers to publish (double-click <i>Published Name</i> to rename).<br/>"
        "2. Click <b>Check</b> to validate CRS, names, duplicates, and connections."
    ),
    "Couches du projet": "Project Layers",
    "Sélection et nommage des couches à publier": "Select and name layers to publish",
    "Couches du projet ({sel}/{total})": "Project Layers ({sel}/{total})",
    "Actualiser les couches depuis QGIS": "Reload layers from QGIS",
    "Tout": "All",
    "Aucun": "None",
    "Couche": "Layer",
    "Source": "Source",
    "SCR": "CRS",
    "Nom publié": "Published Name",
    "Fichier": "File",
    "Mémoire": "Memory",
    "Manquant": "Missing",
    "Santé du projet": "Project Health",
    "Pré-vérification intelligente avant publication": "Smart pre-flight check before publishing",
    "Vérifier": "Check",
    "Non vérifié — cliquez sur Vérifier": "Not checked — click Check",
    "Erreur lecture couches : {exc}": "Layer read error: {exc}",
    "Erreur diagnostic : {exc}": "Diagnostics error: {exc}",
    "{err} erreur(s) • {warn} avertissement(s)": "{err} error(s) • {warn} warning(s)",
    "Prêt avec {warn} avertissement(s)": "Ready with {warn} warning(s)",
    "Projet sain — prêt pour publication": "Project healthy — ready to publish",
    "Corriger": "Fix",
    "Erreur correction : {exc}": "Fix error: {exc}",
    # Step 3 — PublishTab & GeoNode
    "Étape 3 — Publication & Live Sync": "Step 3 — Publish & Live Sync",
    (
        "1. Cliquez sur <b>Publier sur GeoServer</b> pour envoyer données, SVG, étiquettes et opacité.<br/>"
        "2. Utilisez <b>Actualiser (Ctrl+Alt+S)</b> ou activez <b>Sync Auto</b> pour pousser uniquement "
        "les styles modifiés en &lt; 1s."
    ): (
        "1. Click <b>Publish to GeoServer</b> to upload data, SVGs, labels, and opacity.<br/>"
        "2. Use <b>Refresh (Ctrl+Alt+S)</b> or enable <b>Auto-Sync</b> to push only changed styles in &lt; 1s."
    ),
    "Publication & Live Sync": "Publish & Live Sync",
    "Mise à jour non destructive • styles SLD 1.1 + SVG": "Non-destructive update • SLD 1.1 + SVG styles",
    "Prêt": "Ready",
    "Serveur": "Server",
    "Workspace": "Workspace",
    "Mode": "Mode",
    "Couches": "Layers",
    "GeoPackage auto": "Automatic GeoPackage",
    "+ import local": "+ local import",
    "{count} sélectionnée(s)": "{count} selected",
    "non défini": "not set",
    "Layer Group :": "Layer Group:",
    "ex. carte_projet": "e.g. project_map",
    "Publier sur GeoServer": "Publish to GeoServer",
    "Actualiser": "Refresh",
    "Actualisation rapide par empreinte SLD (Ctrl+Alt+S)": "Fast hash-diff SLD refresh (Ctrl+Alt+S)",
    "Sync Auto (temps réel, délai 1,8s)": "Auto-Sync (real-time, 1.8s debounce)",
    "Synchronise automatiquement styles, étiquettes, opacité et ordre dès que vous modifiez QGIS": (
        "Automatically syncs styles, labels, opacity, and layer order whenever QGIS changes"
    ),
    "Inactif": "Inactive",
    "Actif ({count} couche(s))": "Active ({count} layer(s))",
    "Résultats & Historique": "Results & History",
    "Couches publiées, rollback SLD et journal": "Published layers, SLD rollback, and log",
    "Historique ▸": "History ▸",
    "Masquer historique ▾": "Hide history ▾",
    "Journal ▸": "Log ▸",
    "Masquer journal ▾": "Hide log ▾",
    "Statut": "Status",
    "Entrepôt": "Store",
    "Aperçu": "Preview",
    "Révision SLD (5 dernières)": "SLD Revision (last 5)",
    "Restaurer ce style": "Restore this style",
    "Journal détaillé de publication et de Live Sync...": "Detailed publishing and Live Sync log...",
    "URL GeoServer et workspace requis": "GeoServer URL and workspace required",
    "Aucune couche cochée": "No layers checked",
    "Publication...": "Publishing...",
    "Actualisation SLD...": "Refreshing SLD...",
    "{ok} OK • {err} err ({elapsed}s)": "{ok} OK • {err} err ({elapsed}s)",
    "{ok} publiée(s) ({elapsed}s)": "{ok} published ({elapsed}s)",
    "{updated} MAJ • {err} err": "{updated} updated • {err} err",
    "Actualisé ({updated} MAJ • {elapsed}s)": "Refreshed ({updated} updated • {elapsed}s)",
    "Déjà à jour ({elapsed}s)": "Already up to date ({elapsed}s)",
    "Erreur sync : {exc}": "Sync error: {exc}",
    "Style '{pub}' restauré": "Style '{pub}' restored",
    "Erreur rollback : {exc}": "Rollback error: {exc}",
    "Créée": "Created",
    "Mise à jour": "Updated",
    "Ignorée": "Skipped",
    "Erreur": "Error",
    "Ouvrir WMS": "Open WMS",
    "actuel": "current",
    "Connecteur GeoNode (API v2)": "GeoNode Connector (API v2)",
    "Publication directe des données et styles SLD vers un portail GeoNode": (
        "Direct upload of data and SLD styles to a GeoNode portal"
    ),
    "URL GeoNode": "GeoNode URL",
    "Mot de passe ou Token API": "Password or API Token",
    "Mot de passe ou Bearer token": "Password or Bearer token",
    "Utiliser le secret comme Bearer Token OAuth2/API": "Use secret as OAuth2/API Bearer Token",
    "Résumé (métadonnées)": "Abstract (metadata)",
    "Description courte ajoutée aux datasets publiés": "Short description added to published datasets",
    "Tester GeoNode": "Test GeoNode",
    "Publier vers GeoNode": "Publish to GeoNode",
    "Test...": "Testing...",
    "URL GeoNode requise": "GeoNode URL required",
    "Publication GeoNode...": "Publishing to GeoNode...",
    "Envoi GeoNode annulé.": "GeoNode upload cancelled.",
    "GeoNode ({idx}/{total}) : envoi de '{name}'...": "GeoNode ({idx}/{total}): uploading '{name}'...",
    "GeoNode ({idx}/{total}) : traitement de '{name}'...": "GeoNode ({idx}/{total}): processing '{name}'...",
    "GeoNode ({idx}/{total}) : application du style '{name}'...": "GeoNode ({idx}/{total}): applying style '{name}'...",
    "GeoNode ({idx}/{total}) : '{name}' terminé.": "GeoNode ({idx}/{total}): '{name}' done.",
    "{count} couche(s) publiée(s) sur GeoNode": "{count} layer(s) published to GeoNode",
    "Préparation de l'export local...": "Preparing local export...",
    "Export local...": "Local export...",
    "Export local ({idx}/{total}) : {name}...": "Local export ({idx}/{total}): {name}...",
    "Envoi vers GeoNode en arrière-plan...": "Uploading to GeoNode in background...",
    "{count} publiée(s) sur GeoNode": "{count} published to GeoNode",
    # Step 4 — WebGISTab
    "Étape 4 — Carte WebGIS & Partage": "Step 4 — WebGIS Map & Sharing",
    (
        "• <b>Publier en ligne (24h/24)</b> : exporte vos couches en GeoJSON + styles vers "
        "<b>Cloudflare Pages</b> (gratuit, sans GeoServer, accessible PC éteint).<br/>"
        "• <b>Aperçu local (Wi-Fi)</b> : carte GeoServer instantanée avec mise à jour "
        "automatique en direct et QR Code pour vos appareils sur le même Wi-Fi."
    ): (
        "• <b>Publish Online (24/7)</b>: exports your layers to GeoJSON + styles on "
        "<b>Cloudflare Pages</b> (free, no GeoServer needed, works with PC off).<br/>"
        "• <b>Local Preview (Wi-Fi)</b>: instant GeoServer map with live auto-refresh "
        "and QR Code for devices on your local Wi-Fi."
    ),
    "Publier en ligne (24h/24)": "Publish Online (24/7)",
    "Aperçu local (Wi-Fi)": "Local Preview (Wi-Fi)",
    "Paramètres de la carte": "Map Settings",
    "Carte interactive MapLibre GL JS • légende, popups, recherche et mesures": (
        "Interactive MapLibre GL JS map • legend, popups, search, and measurements"
    ),
    "Titre de la carte": "Map Title",
    "Carte Interactive QGIS": "Interactive QGIS Map",
    "ex. Atlas Sanitaire": "e.g. Health Atlas",
    "Fond de carte": "Basemap",
    "OSM Standard": "OSM Standard",
    "Plan Rues (Esri)": "Streets (Esri)",
    "Clair (Esri)": "Light (Esri)",
    "Sombre (Esri)": "Dark (Esri)",
    "Topographique (Esri)": "Topographic (Esri)",
    "Satellite (Esri)": "Satellite (Esri)",
    "Carto Clair": "Light (Esri)",
    "Carto Sombre": "Dark (Esri)",
    "Aucun fond": "None",
    "Recherche": "Search",
    "Mesures": "Measure",
    "Géolocalisation": "Geolocate",
    "Cloudflare Pages (24h/24)": "Cloudflare Pages (24/7)",
    "Hébergement HTTPS gratuit • fonctionne même sans GeoServer": "Free HTTPS hosting • works even without GeoServer",
    "Configuration en 1 minute": "1-Minute Setup",
    (
        '1. Ouvrez <a href="https://dash.cloudflare.com/profile/api-tokens">Cloudflare API Tokens</a> → <b>+ Create token</b>.<br/>'
        '2. Saisissez un nom, puis cliquez sur <b>Start from scratch (Custom)</b> → <b>Start with an Account policy</b>.<br/>'
        '3. Dans la barre de recherche <i>Permissions</i>, cochez <b>uniquement ces 2 cases</b> :<br/>'
        '&nbsp;&nbsp;☑ <i>Developer Platform</i> → <b>Cloudflare Pages : Edit</b> <i>(obligatoire)</i><br/>'
        '&nbsp;&nbsp;☑ <i>Account &amp; Billing</i> → <b>Account Settings : Read</b> <i>(auto-détection Account ID)</i><br/>'
        '4. Cliquez sur <b>Continue to summary</b> → <b>Create Token</b>, collez-le ici puis cliquez sur <b>Auto-détecter</b>. '
        '<a href="https://thiamgeo.github.io/geosync-studio/#cloudflare-token">Guide illustré ↗</a>'
    ): (
        '1. Open <a href="https://dash.cloudflare.com/profile/api-tokens">Cloudflare API Tokens</a> → <b>+ Create token</b>.<br/>'
        '2. Enter a name, then click <b>Start from scratch (Custom)</b> → <b>Start with an Account policy</b>.<br/>'
        '3. In the <i>Permissions</i> search box, check <b>only these 2 boxes</b>:<br/>'
        '&nbsp;&nbsp;☑ <i>Developer Platform</i> → <b>Cloudflare Pages: Edit</b> <i>(required)</i><br/>'
        '&nbsp;&nbsp;☑ <i>Account &amp; Billing</i> → <b>Account Settings: Read</b> <i>(Account ID auto-detection)</i><br/>'
        '4. Click <b>Continue to summary</b> → <b>Create Token</b>, paste it here and click <b>Auto-detect</b>. '
        '<a href="https://thiamgeo.github.io/geosync-studio/#cloudflare-token">Illustrated guide ↗</a>'
    ),
    "Token API Cloudflare": "Cloudflare API Token",
    "Collez votre jeton API Cloudflare (Pages: Edit)": "Paste your Cloudflare API token (Pages: Edit)",
    "Account ID (auto-détecté si vide)": "Account ID (auto-detected if blank)",
    "Auto-détecté via le Token": "Auto-detected from Token",
    "Auto-détecter": "Auto-detect",
    "Détecter automatiquement votre Account ID Cloudflare": "Automatically detect your Cloudflare Account ID",
    "Nom du projet (URL permanente)": "Project Name (permanent URL)",
    "ex. carte-sante-dakar": "e.g. my-project-map",
    "Lien permanent : https://{slug}.pages.dev": "Permanent link: https://{slug}.pages.dev",
    "Tester": "Test",
    "Publier / Actualiser 24h/24": "Publish / Update 24/7",
    "Auto-actualiser le lien en ligne lors des changements QGIS": (
        "Auto-update online link on QGIS project changes"
    ),
    "Redéploie automatiquement la carte Cloudflare Pages après chaque modification dans QGIS": (
        "Automatically redeploy the Cloudflare Pages map after any QGIS edit"
    ),
    "Sync...": "Syncing...",
    "Changements QGIS détectés — mise à jour Cloudflare imminente...": (
        "QGIS edits detected — updating Cloudflare shortly..."
    ),
    "Modifié": "Outdated",
    (
        "Changements QGIS détectés — cliquez sur « Publier / Actualiser 24h/24 » "
        "pour actualiser le lien en ligne."
    ): (
        "QGIS edits detected — click 'Publish / Update 24/7' to update the online link."
    ),
    "Actualisation locale : {exc}": "Local refresh error: {exc}",
    "Exporter en archive ZIP (hors-ligne)": "Export as ZIP archive (offline)",
    "Exporter en dossier local (hors-ligne / ZIP)": "Export to local folder (offline / ZIP)",
    "Enregistrer le site WebGIS en archive ZIP": "Save WebGIS site as ZIP archive",
    "Archive ZIP (*.zip)": "ZIP Archive (*.zip)",
    "ZIP prêt": "ZIP ready",
    "Archive créée : {name}": "Archive created: {name}",
    "Aperçu local & Wi-Fi (GeoServer)": "Local & Wi-Fi Preview (GeoServer)",
    "Diffuse votre carte GeoServer sur ce PC et votre réseau Wi-Fi": "Serves your GeoServer map on this PC and Wi-Fi",
    "Arrêté": "Stopped",
    "Port HTTP :": "HTTP Port:",
    "Synchro auto prête": "Live sync ready",
    "Synchro en direct active": "Live sync active",
    "Synchronisé • v{ver} ({count})": "Synced • v{ver} ({count})",
    "Démarrer l'aperçu": "Start Preview",
    "Arrêter l'aperçu": "Stop Preview",
    "Tunnel HTTPS": "HTTPS Tunnel",
    "Optionnel : génère un lien Internet temporaire via cloudflared (si installé)": (
        "Optional: generates a temporary public URL via cloudflared (if installed)"
    ),
    "Lien partagé & QR Code": "Shared Link & QR Code",
    "Scannez sur smartphone ou partagez le lien direct": "Scan on mobile or share the direct link",
    (
        "Le lien partagé et le QR Code apparaîtront ici dès la publication en ligne "
        "ou le démarrage de l'aperçu Wi-Fi."
    ): (
        "The shared URL and QR Code will appear here once published online or when Wi-Fi preview starts."
    ),
    "Copier": "Copy",
    "Ouvrir": "Open",
    "Ce PC :": "This PC:",
    "Wi-Fi (Mac / PC / Tél.) :": "Wi-Fi (Mac / PC / Phone):",
    "Wi-Fi (téléphone) :": "Wi-Fi (phone):",
    "Lien permanent 24h/24 (Cloudflare Pages) — scannez le QR Code ou partagez ce lien.": (
        "Permanent 24/7 link (Cloudflare Pages) — scan the QR Code or share this URL."
    ),
    "Archive ZIP créée : {name} — décompressez-la puis double-cliquez sur index.html.": (
        "ZIP archive created: {name} — extract it, then double-click index.html."
    ),
    "Dossier WebGIS autonome créé : {name} (ouvrable directement en double-cliquant sur index.html).": (
        "Standalone WebGIS folder created: {name} (opens directly by double-clicking index.html)."
    ),
    "Tunnel HTTPS temporaire actif — accessible depuis n'importe quel appareil.": (
        "Temporary HTTPS tunnel active — reachable from any device."
    ),
    (
        "Sur ce PC : utilisez 127.0.0.1. Sur un autre appareil (MacBook, PC, téléphone sur le même Wi-Fi) : "
        "utilisez le lien 192.168... ou scannez le QR Code. Si bloqué, passez le Wi-Fi Windows en « Réseau privé »."
    ): (
        "On this PC: use 127.0.0.1. On another device (MacBook, PC, phone on same Wi-Fi): "
        "use the 192.168... link or scan the QR Code. If blocked, switch Windows Wi-Fi to Private network."
    ),
    (
        "Sur ce PC, cliquez sur Ouvrir (127.0.0.1). Sur téléphone (même Wi-Fi), "
        "scannez le QR Code (autorisez QGIS dans le pare-feu Windows si besoin)."
    ): (
        "On this PC, click Open (127.0.0.1). On a phone (same Wi-Fi), "
        "scan the QR Code (allow QGIS in Windows Firewall if needed)."
    ),
    "Aperçu local prêt — cliquez sur Ouvrir pour afficher la carte dans le navigateur.": (
        "Local preview ready — click Open to view the map in your browser."
    ),
    "Scannez ce QR Code avec un téléphone ou partagez le lien ci-dessus.": (
        "Scan this QR Code with your phone or share the link above."
    ),
    "Lien copié : {url}": "Link copied: {url}",
    "Choisir un dossier où enregistrer le site WebGIS autonome": "Choose a folder to save the standalone WebGIS site",
    "Exporté dans {name}": "Exported to {name}",
    "Dossier WebGIS autonome créé : {name} (prêt pour Cloudflare, Netlify ou GitHub Pages).": (
        "Standalone WebGIS folder created: {name} (ready for Cloudflare, Netlify, or GitHub Pages)."
    ),
    "Erreur export : {exc}": "Export error: {exc}",
    "Flux WMS GeoServer": "GeoServer WMS Services",
    "Liens directs OpenLayers et GetCapabilities": "Direct OpenLayers and GetCapabilities links",
    "Publiez vos couches à l'étape 3 si vous souhaitez aussi utiliser les flux WMS GeoServer.": (
        "Publish your layers in Step 3 if you also want to use GeoServer WMS links."
    ),
    "Collez d'abord votre Token API": "Paste your API Token first",
    "Détection...": "Detecting...",
    "Token API Cloudflare requis": "Cloudflare API Token required",
    "Export GeoJSON & styles...": "Exporting GeoJSON & styles...",
    "Préparation des couches & styles...": "Preparing layers & styles...",
    "En ligne ({hhmm}) • {tot} fichiers ({up} modifiés • {s}s)": (
        "Online ({hhmm}) • {tot} files ({up} updated • {s}s)"
    ),
    "En ligne • {tot} fichiers ({up} modifiés • {s}s)": "Online • {tot} files ({up} updated • {s}s)",
    "En ligne ({up}/{tot} envoyés • {s}s)": "Live ({up}/{tot} uploaded • {s}s)",
    "En ligne": "Online",
    "Connecté": "Connected",
    "Attention": "Warning",
    "Export...": "Exporting...",
    "Envoi...": "Uploading...",
    "En direct • :{port}": "Live • :{port}",
    "cloudflared non installé — utilisez le mode en ligne 24h/24": "cloudflared not installed — use 24/7 online mode",
    "Démarrage tunnel HTTPS...": "Starting HTTPS tunnel...",
    "Tunnel HTTPS actif": "HTTPS tunnel active",
    "URL tunnel non reçue à temps": "Tunnel URL not received in time",
    "Tunnel : {exc}": "Tunnel: {exc}",
    "<b>Workspace :</b> {ws}": "<b>Workspace:</b> {ws}",
    "<b>WMS GetCapabilities :</b> <a href='{url}'>Ouvrir XML Capabilities</a>": (
        "<b>WMS GetCapabilities:</b> <a href='{url}'>Open XML Capabilities</a>"
    ),
    "<b>Layer Group ({grp}) :</b> <a href='{url}'>Ouvrir la carte complète</a>": (
        "<b>Layer Group ({grp}):</b> <a href='{url}'>Open Full Map</a>"
    ),
    "• <b>{name}</b> — <a href='{url}'>Aperçu OpenLayers</a>": (
        "• <b>{name}</b> — <a href='{url}'>OpenLayers Preview</a>"
    ),
    "Afficher / masquer": "Show / hide",
    "Moteur MapLibre ou Leaflet • thème, popups, table et outils sans code": (
        "MapLibre or Leaflet engine • theme, popups, attribute table & no-code UI"
    ),
    "Moteur cartographique": "Mapping engine",
    "Thème visuel": "Visual theme",
    "MapLibre GL JS (WebGL)": "MapLibre GL JS (WebGL)",
    "Leaflet (Léger)": "Leaflet (Lightweight)",
    "MapLibre GL JS (WebGL rapide, 3D, export PNG) ou Leaflet (léger, compatibilité maximale)": (
        "MapLibre GL JS (fast WebGL, 3D tilt, PNG export) or Leaflet (lightweight, broad compatibility)"
    ),
    "Clair moderne": "Modern Light",
    "Flottant (plein écran)": "Floating (full-bleed)",
    "Sombre Studio": "Dark Studio",
    "Institutionnel": "Editorial",
    "Bleu Océan": "Ocean Blue",
    "Émeraude": "Emerald",
    "Indigo": "Indigo",
    "Ardoise": "Slate",
    "Ambre": "Amber",
    "Corail": "Coral",
    "Standard (lisible)": "Standard (readable)",
    "Confort (grande)": "Comfort (large)",
    "Popup enrichi": "Rich popup",
    "Panneau latéral": "Side inspector panel",
    "Ouvert à gauche": "Open on left",
    "Ouvert à droite": "Open on right",
    "Replié au démarrage": "Collapsed on load",
    "Table attributaire": "Attribute table",
    "Export PNG": "PNG export",
    "Vue 3D": "3D tilt",
    "Clair / Sombre": "Light / Dark",
    "Personnalisation UI / UX ▸": "UI / UX Customization ▸",
    "Personnalisation UI / UX ▾": "UI / UX Customization ▾",
    "Couleur d'accent": "Accent color",
    "Taille des textes": "Font scale",
    "Affichage attributs": "Feature info mode",
    "Panneau couches": "Layers drawer",
    "Description": "Description",
    "Courte note sur la carte ou les sources (optionnel)": "Short map or data-source note (optional)",
    "Auteur / organisme": "Author / organization",
    "ex. Direction SIG": "e.g. GIS Department",
    "Bouton plein écran": "Fullscreen button",
    "Export ZIP...": "Exporting ZIP...",
    "Export couche {name}...": "Exporting layer {name}...",
    "Génération de la carte WebGIS...": "Building WebGIS bundle...",
    "Compression ZIP ({done}/{tot})...": "Compressing ZIP ({done}/{tot})...",
    "Préparation...": "Preparing...",
    "Vérification de GeoServer...": "Checking GeoServer...",
    "Synchronisation des styles SLD...": "Syncing SLD styles...",
    "Génération de la carte GeoServer...": "Building GeoServer map...",
    "Démarrage du serveur local HTTP...": "Starting local HTTP server...",
    "Aucune couche détectée dans le projet QGIS actif.\nAjoutez une couche puis cliquez sur Actualiser.": (
        "No layers found in the active QGIS project.\nAdd a layer, then click Refresh."
    ),
    "Aucune couche publiée pour l'instant — cliquez sur « Publier sur GeoServer » ci-dessus.": (
        "No layers published yet — click 'Publish to GeoServer' above."
    ),
    "Aucune couche vectorielle cochée à exporter. Cochez au moins une couche dans l'étape 2 (ou ouvrez un projet QGIS).": (
        "No vector layers checked to export. Check at least one layer in Step 2 (or open a QGIS project)."
    ),
    "Cochez au moins une couche à afficher dans la carte.": "Check at least one layer to display on the map.",
    "Cochez pour copier aussi vos fichiers locaux (Shapefile, GeoPackage, mémoire) dans PostgreSQL. Laissez décoché pour publier vos tables PostGIS en direct et vos fichiers locaux via GeoPackage.": (
        "Check to also copy local files (Shapefile, GeoPackage, memory) into PostgreSQL. Leave unchecked to publish live PostGIS tables and local files via GeoPackage."
    ),
    "Comment obtenir un Token gratuit ? (1 min)": "How to get a free Token? (1 min)",
    "Configurez d'abord votre serveur GeoServer et votre workspace à l'étape 1.": (
        "Configure your GeoServer URL and workspace in Step 1 first."
    ),
    "Copié": "Copied",
    "Crée une archive .zip autonome ouvrable directement sans serveur (index.html)": (
        "Create a self-contained .zip archive that opens directly without a server (index.html)"
    ),
    "Créer un Token ↗": "Create Token ↗",
    "Double-cliquez pour renommer": "Double-click to rename",
    "Met à jour uniquement les styles SLD modifiés en < 1s (Ctrl+Alt+S)": (
        "Updates only modified SLD styles in < 1s (Ctrl+Alt+S)"
    ),
    "Protection non destructive active": "Non-destructive protection active",
    "Prêt à partager ci-dessus": "Ready to share above",
    "Rechercher une couche...": "Filter layers...",
    "Redéploie automatiquement la carte Cloudflare Pages après chaque modification dans QGIS (compression GZIP + découpage automatique des couches > 22 Mo)": (
        "Automatically redeploy the Cloudflare Pages map after any QGIS edit (automatic GZIP compression & sharding for layers > 22 MB)"
    ),
    "Regroupe toutes les couches publiées en une seule couche WMS composite dans GeoServer, dans l'ordre QGIS": (
        "Groups all published layers into a single composite WMS layer in GeoServer, preserving QGIS layer order"
    ),
    "Sync Auto (styles en direct)": "Auto-Sync (live styles)",
    "Sync auto du lien en ligne (modifs QGIS)": "Auto-sync online link (QGIS edits)",
    "Synchronise automatiquement styles, étiquettes, opacité et ordre dès que vous modifiez QGIS (délai anti-rebond 1,8s)": (
        "Automatically syncs styles, labels, opacity and layer order on QGIS edits (1.8s debounce)"
    ),
    "ex. ma_base_sig": "e.g. my_gis_db",
    "Fermer": "Close",
    "Mise à jour v{ver} disponible": "Update v{ver} available",
    "Mettre à jour": "Update",
    "Ignorer pour cette session": "Dismiss for this session",
    "Ouvrir la documentation ↗": "Open Documentation ↗",
    "Ouvrir la documentation GitHub ↗": "Open GitHub Documentation ↗",
    "Publication fluide de projets QGIS vers GeoServer et GeoNode (PostGIS direct, GeoPackage, SLD 1.1 haute fidélité, Sync Auto) et partage 24h/24 de cartes WebGIS interactives MapLibre GL JS (Cloudflare Pages, Aperçu Wi-Fi & QR Code).": (
        "Seamless publishing of QGIS projects to GeoServer and GeoNode (live PostGIS, GeoPackage, high-fidelity SLD 1.1, Auto-Sync) and 24/7 sharing of interactive MapLibre GL JS WebGIS maps (Cloudflare Pages, Wi-Fi Preview & QR Code)."
    ),
    "À propos / Documentation": "About / Documentation",
    "À propos de GeoSync Studio": "About GeoSync Studio",
    "À propos de GeoSync Studio & Documentation GitHub": "About GeoSync Studio & GitHub Documentation",
    "URL GeoServer requise": "GeoServer URL required",
    "{count} publiée(s)": "{count} published",
    "{count} couche(s) • GeoSync Studio": "{count} layer(s) • GeoSync Studio",
    "{count} entité(s)": "{count} feature(s)",
    "Aperçu local & Wi-Fi": "Local & Wi-Fi Preview",
    "Diffuse votre carte sur ce PC et votre réseau Wi-Fi (symbologie exacte)": (
        "Serves your map on this PC and Wi-Fi network (exact QGIS symbology)"
    ),
    "Moteur :": "Engine:",
    "QGIS natif (symbologie exacte)": "Native QGIS (exact symbology)",
    "GeoServer WMS (Live Sync)": "GeoServer WMS (Live Sync)",
    "QGIS natif reproduit fidèlement toutes vos symbologies (hachures, motifs, icônes) sur le Wi-Fi local sans GeoServer.": (
        "Native QGIS faithfully renders all your QGIS symbologies (hatches, patterns, icons) over local Wi-Fi without GeoServer."
    ),
    "GeoServer indisponible ou couches non publiées — mode QGIS natif activé": (
        "GeoServer unavailable or layers not published — native QGIS mode active"
    ),
    "Projet QGIS": "QGIS Project",
}


def resolve_language_from_locale(locale_str: str) -> str:
    """Return 'fr' for French locales ('fr', 'fr_FR', etc.), 'en' for all others."""
    loc = str(locale_str or "").strip().lower()
    if loc.startswith("fr"):
        return "fr"
    return "en"


def set_language_override(lang: str | None) -> None:
    """Override detected language in memory (intended for automated tests)."""
    global _LANG_OVERRIDE
    if lang is None:
        _LANG_OVERRIDE = None
    else:
        _LANG_OVERRIDE = "fr" if str(lang).lower().startswith("fr") else "en"


def get_language() -> str:
    """Detect active UI language automatically from QGIS's configured locale."""
    if _LANG_OVERRIDE in ("fr", "en"):
        return _LANG_OVERRIDE
    try:
        app_loc = str(QgsApplication.locale() or "").strip()
        if app_loc:
            return resolve_language_from_locale(app_loc)
    except Exception as exc:
        _logger.debug("Unable to read QgsApplication.locale(): %s", exc)
    user_loc = str(QSettings().value("locale/userLocale", "fr") or "fr")
    return resolve_language_from_locale(user_loc)


def tr(text_fr: str, **kwargs) -> str:
    """Translate text_fr to QGIS's active language ('fr' or 'en') with optional formatting."""
    lang = get_language()
    template = _TRANSLATIONS_EN.get(text_fr, text_fr) if lang == "en" else text_fr
    if kwargs:
        return template.format(**kwargs)
    return template
