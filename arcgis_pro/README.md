# GeoSync Studio pour ArcGIS Pro (`GeoSyncStudio.pyt`)

**GeoSync Studio** apporte à **ArcGIS Pro (3.x)** le même moteur de publication et de WebGIS autonome que sur QGIS, sans installation de paquets externes :

1. **Exporter carte WebGIS (Archive ZIP hors-ligne)** — MapLibre GL JS ou Leaflet Canvas, thèmes, barre de recherche, table attributaire redimensionnable, mise en page PNG haute résolution (rose des vents, légende groupée, échelle, auteur, projection, *Zoom to Layer*).
2. **Publier WebGIS en ligne 24h/24 (Cloudflare Pages)** — hébergement statique gratuit sans limite de stockage.
3. **Aperçu WebGIS local & Wi-Fi** — serveur HTTP instantané + QR Code SVG pour tester sur PC et smartphone.
4. **Publier vers GeoServer** — publication non destructive en GeoPackage / GeoTIFF + styles SLD 1.1 issus des rendus CIM d'ArcGIS Pro.
5. **Publier vers GeoNode (API v2)** — envoi direct de datasets et styles SLD vers un portail GeoNode.

---

## Installation dans ArcGIS Pro (en 3 clics)

1. Décompressez `geosync_studio_arcgis_pro.zip` dans le dossier de votre choix (ou utilisez directement le dossier `arcgis_pro/` du dépôt).
2. Dans **ArcGIS Pro**, ouvrez l'onglet **Insert (Insérer)** &rarr; **Toolbox** &rarr; **Add Python Toolbox (Ajouter une boîte à outils Python)**.
   *(Ou depuis la fenêtre **Catalog / Catalogue** : clic droit sur **Toolboxes** &rarr; **Add Toolbox**, puis sélectionnez `GeoSyncStudio.pyt`.)*
3. Développez **GeoSync Studio** et lancez l'outil souhaité : si vous laissez le champ **Couches** vide, toutes les couches **visibles** de la carte active sont utilisées automatiquement.
