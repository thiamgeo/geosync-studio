using ArcGIS.Core.CIM;
using ArcGIS.Desktop.Core.Geoprocessing;
using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using ArcGIS.Desktop.Mapping.Events;
using GeoSyncStudioArcGIS.Models;
using Microsoft.Win32;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Input;

namespace GeoSyncStudioArcGIS;

internal sealed class SimpleCommand : ICommand
{
    private readonly Action<object?> _execute;
    private readonly Func<object?, bool>? _canExecute;

    public SimpleCommand(Action<object?> execute, Func<object?, bool>? canExecute = null)
    {
        _execute = execute;
        _canExecute = canExecute;
    }

    public event EventHandler? CanExecuteChanged;
    public bool CanExecute(object? parameter) => _canExecute?.Invoke(parameter) ?? true;
    public void Execute(object? parameter) => _execute(parameter);
    public void RaiseCanExecuteChanged() => CanExecuteChanged?.Invoke(this, EventArgs.Empty);
}

internal sealed class PersistedSettings
{
    public string GeoServerUrl { get; set; } = "http://localhost:8080/geoserver";
    public string GeoServerUser { get; set; } = "admin";
    public string GeoServerWorkspace { get; set; } = "geosync";
    public string GeoNodeUrl { get; set; } = "";
    public string GeoNodeUser { get; set; } = "";
    public bool GeoNodeUseBearer { get; set; }
    public string GeoNodeAbstract { get; set; } = "";
    public string MapTitle { get; set; } = "";
    public string Engine { get; set; } = "MapLibre GL JS (WebGL, 3D, Export PNG)";
    public string Basemap { get; set; } = "OSM Standard";
    public string UiTheme { get; set; } = "Clair moderne";
    public string AccentColor { get; set; } = "Bleu Océan";
    public string Author { get; set; } = "";
    public string Description { get; set; } = "";
    public string CloudflareProject { get; set; } = "ma-carte-webgis";
    public string CloudflareAccountId { get; set; } = "";
    public string LocalPort { get; set; } = "8765";
    public bool AutoSyncEnabled { get; set; } = true;
}

internal class GeoSyncDockPaneViewModel : DockPane, INotifyPropertyChanged
{
    public const string DockPaneId = "GeoSyncStudio_DockPane";

    private static readonly HttpClient SharedHttp = new() { Timeout = TimeSpan.FromSeconds(15) };
    private static readonly string SettingsPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
        "GeoSyncStudio",
        "arcgis_pro_settings.json"
    );

    private int _activeStepIndex;
    private bool _isWorking;
    private string _busyMessage = "";
    private string _activeMapName = "Aucune carte";
    private string _layerSummary = "0 couche sélectionnée";

    // GeoServer
    private string _geoServerUrl = "http://localhost:8080/geoserver";
    private string _geoServerUser = "admin";
    private string _geoServerPassword = "";
    private string _geoServerWorkspace = "geosync";
    private bool _createLayerGroup;
    private string _layerGroupName = "";
    private string _geoServerStatus = "Non testé";

    // GeoNode
    private string _geoNodeUrl = "";
    private string _geoNodeUser = "";
    private string _geoNodeSecret = "";
    private bool _geoNodeUseBearer;
    private string _geoNodeAbstract = "";
    private string _geoNodeStatus = "Non testé";

    // Publish status
    private string _publishStatus = "Cochez vos couches à l'étape 2 puis publiez vers GeoServer ou GeoNode.";

    // WebGIS
    private string _mapTitle = "";
    private string _selectedEngine = "MapLibre GL JS (WebGL, 3D, Export PNG)";
    private string _selectedBasemap = "OSM Standard";
    private string _selectedUiTheme = "Clair moderne";
    private string _selectedAccentColor = "Bleu Océan";
    private string _author = "";
    private string _description = "";
    private string _cloudflareProject = "ma-carte-webgis";
    private string _cloudflareToken = "";
    private string _cloudflareAccountId = "";
    private string _localPort = "8765";
    private bool _autoSyncEnabled = true;
    private bool _isPreviewRunning;
    private string _webgisStatus = "Prêt : exportez en ZIP, lancez l'aperçu Wi-Fi ou publiez 24h/24.";
    private string _shareUrl = "";
    private string _wifiUrl = "";

    private System.Threading.Timer? _autoSyncTimer;
    private bool _isAutoSyncing;
    private bool _syncPending;
    private DateTime _lastSyncDoneUtc = DateTime.MinValue;

    public ObservableCollection<LayerItem> Layers { get; } = new();

    public List<string> Engines { get; } = new()
    {
        "MapLibre GL JS (WebGL, 3D, Export PNG)",
        "Leaflet Canvas (Léger)",
    };

    public List<string> Basemaps { get; } = new()
    {
        "OSM Standard",
        "Plan Rues (Esri)",
        "Clair (Esri)",
        "Sombre (Esri)",
        "Topographique (Esri)",
        "Satellite (Esri)",
        "Aucun fond",
    };

    public List<string> UiThemes { get; } = new()
    {
        "Clair moderne",
        "Flottant (plein écran)",
        "Sombre Studio",
        "Institutionnel",
    };

    public List<string> AccentColors { get; } = new()
    {
        "Bleu Océan",
        "Émeraude",
        "Indigo",
        "Ardoise",
        "Ambre",
        "Corail",
    };

    public GeoSyncDockPaneViewModel()
    {
        _activeStepIndex = 0;
        LoadSettings();

        SelectStepCommand = new SimpleCommand(p =>
        {
            if (int.TryParse(p?.ToString(), out int idx)) ActiveStepIndex = idx;
        });
        NextStepCommand = new SimpleCommand(_ => ActiveStepIndex = Math.Min(3, ActiveStepIndex + 1));
        PrevStepCommand = new SimpleCommand(_ => ActiveStepIndex = Math.Max(0, ActiveStepIndex - 1));

        RefreshLayersCommand = new SimpleCommand(_ => _ = RefreshLayersAsync());
        SelectAllLayersCommand = new SimpleCommand(_ => SetAllSelection(true, onlyVisible: false));
        SelectVisibleLayersCommand = new SimpleCommand(_ => SetAllSelection(true, onlyVisible: true));
        ClearLayersCommand = new SimpleCommand(_ => SetAllSelection(false, onlyVisible: false));

        TestGeoServerCommand = new SimpleCommand(_ => _ = TestGeoServerAsync(), _ => !IsWorking);
        TestGeoNodeCommand = new SimpleCommand(_ => _ = TestGeoNodeAsync(), _ => !IsWorking);

        PublishGeoServerCommand = new SimpleCommand(_ => _ = PublishGeoServerAsync(), _ => !IsWorking);
        PublishGeoNodeCommand = new SimpleCommand(_ => _ = PublishGeoNodeAsync(), _ => !IsWorking);

        ExportZipCommand = new SimpleCommand(_ => _ = ExportWebGISZipAsync(), _ => !IsWorking);
        TogglePreviewCommand = new SimpleCommand(_ => _ = ToggleLocalPreviewAsync(), _ => !IsWorking);
        DeployCloudflareCommand = new SimpleCommand(_ => _ = DeployCloudflareAsync(), _ => !IsWorking);

        OpenShareUrlCommand = new SimpleCommand(_ => OpenUrl(ShareUrl));
        CopyShareUrlCommand = new SimpleCommand(_ => CopyText(ShareUrl));
        CopyWifiUrlCommand = new SimpleCommand(_ => CopyText(WifiUrl));
        OpenDocsCommand = new SimpleCommand(_ => OpenUrl("https://thiamgeo.github.io/geosync-studio/"));

        ActiveMapViewChangedEvent.Subscribe(_args => { OnArcGisMapChanged(refreshList: true); });
        LayersAddedEvent.Subscribe(_args => { OnArcGisMapChanged(refreshList: true); });
        LayersRemovedEvent.Subscribe(_args => { OnArcGisMapChanged(refreshList: true); });
        LayersMovedEvent.Subscribe(_args => { OnArcGisMapChanged(refreshList: true); });
        MapMemberPropertiesChangedEvent.Subscribe(_args => { OnArcGisMapChanged(refreshList: false); });
    }

    protected override Task InitializeAsync() => RefreshLayersAsync();

    public ICommand SelectStepCommand { get; }
    public ICommand NextStepCommand { get; }
    public ICommand PrevStepCommand { get; }
    public ICommand RefreshLayersCommand { get; }
    public ICommand SelectAllLayersCommand { get; }
    public ICommand SelectVisibleLayersCommand { get; }
    public ICommand ClearLayersCommand { get; }
    public ICommand TestGeoServerCommand { get; }
    public ICommand TestGeoNodeCommand { get; }
    public ICommand PublishGeoServerCommand { get; }
    public ICommand PublishGeoNodeCommand { get; }
    public ICommand ExportZipCommand { get; }
    public ICommand TogglePreviewCommand { get; }
    public ICommand DeployCloudflareCommand { get; }
    public ICommand OpenShareUrlCommand { get; }
    public ICommand CopyShareUrlCommand { get; }
    public ICommand CopyWifiUrlCommand { get; }
    public ICommand OpenDocsCommand { get; }

    public int ActiveStepIndex
    {
        get => _activeStepIndex;
        set
        {
            int clamped = Math.Max(0, Math.Min(3, value));
            if (_activeStepIndex != clamped)
            {
                _activeStepIndex = clamped;
                NotifyPropertyChanged(nameof(ActiveStepIndex));
                NotifyPropertyChanged(nameof(IsStep0));
                NotifyPropertyChanged(nameof(IsStep1));
                NotifyPropertyChanged(nameof(IsStep2));
                NotifyPropertyChanged(nameof(IsStep3));
                if (clamped == 1) _ = RefreshLayersAsync();
            }
        }
    }

    public bool IsStep0 => ActiveStepIndex == 0;
    public bool IsStep1 => ActiveStepIndex == 1;
    public bool IsStep2 => ActiveStepIndex == 2;
    public bool IsStep3 => ActiveStepIndex == 3;

    public bool IsWorking
    {
        get => _isWorking;
        set
        {
            if (_isWorking != value)
            {
                _isWorking = value;
                NotifyPropertyChanged(nameof(IsWorking));
                ((SimpleCommand)TestGeoServerCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)TestGeoNodeCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)PublishGeoServerCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)PublishGeoNodeCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)ExportZipCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)TogglePreviewCommand).RaiseCanExecuteChanged();
                ((SimpleCommand)DeployCloudflareCommand).RaiseCanExecuteChanged();
            }
        }
    }

    public string BusyMessage { get => _busyMessage; set { _busyMessage = value; NotifyPropertyChanged(nameof(BusyMessage)); } }
    public string ActiveMapName { get => _activeMapName; set { _activeMapName = value; NotifyPropertyChanged(nameof(ActiveMapName)); } }
    public string LayerSummary { get => _layerSummary; set { _layerSummary = value; NotifyPropertyChanged(nameof(LayerSummary)); } }

    public string GeoServerUrl { get => _geoServerUrl; set { _geoServerUrl = value; NotifyPropertyChanged(nameof(GeoServerUrl)); SaveSettings(); } }
    public string GeoServerUser { get => _geoServerUser; set { _geoServerUser = value; NotifyPropertyChanged(nameof(GeoServerUser)); SaveSettings(); } }
    public string GeoServerPassword { get => _geoServerPassword; set { _geoServerPassword = value; NotifyPropertyChanged(nameof(GeoServerPassword)); } }
    public string GeoServerWorkspace { get => _geoServerWorkspace; set { _geoServerWorkspace = value; NotifyPropertyChanged(nameof(GeoServerWorkspace)); SaveSettings(); } }
    public bool CreateLayerGroup { get => _createLayerGroup; set { _createLayerGroup = value; NotifyPropertyChanged(nameof(CreateLayerGroup)); } }
    public string LayerGroupName { get => _layerGroupName; set { _layerGroupName = value; NotifyPropertyChanged(nameof(LayerGroupName)); } }
    public string GeoServerStatus { get => _geoServerStatus; set { _geoServerStatus = value; NotifyPropertyChanged(nameof(GeoServerStatus)); } }

    public string GeoNodeUrl { get => _geoNodeUrl; set { _geoNodeUrl = value; NotifyPropertyChanged(nameof(GeoNodeUrl)); SaveSettings(); } }
    public string GeoNodeUser { get => _geoNodeUser; set { _geoNodeUser = value; NotifyPropertyChanged(nameof(GeoNodeUser)); SaveSettings(); } }
    public string GeoNodeSecret { get => _geoNodeSecret; set { _geoNodeSecret = value; NotifyPropertyChanged(nameof(GeoNodeSecret)); } }
    public bool GeoNodeUseBearer { get => _geoNodeUseBearer; set { _geoNodeUseBearer = value; NotifyPropertyChanged(nameof(GeoNodeUseBearer)); SaveSettings(); } }
    public string GeoNodeAbstract { get => _geoNodeAbstract; set { _geoNodeAbstract = value; NotifyPropertyChanged(nameof(GeoNodeAbstract)); SaveSettings(); } }
    public string GeoNodeStatus { get => _geoNodeStatus; set { _geoNodeStatus = value; NotifyPropertyChanged(nameof(GeoNodeStatus)); } }
    public string PublishStatus { get => _publishStatus; set { _publishStatus = value; NotifyPropertyChanged(nameof(PublishStatus)); } }

    public string MapTitle { get => _mapTitle; set { if (_mapTitle != value) { _mapTitle = value; NotifyPropertyChanged(nameof(MapTitle)); SaveSettings(); ScheduleAutoSync(); } } }
    public string SelectedEngine { get => _selectedEngine; set { if (_selectedEngine != value) { _selectedEngine = value; NotifyPropertyChanged(nameof(SelectedEngine)); SaveSettings(); ScheduleAutoSync(); } } }
    public string SelectedBasemap { get => _selectedBasemap; set { if (_selectedBasemap != value) { _selectedBasemap = value; NotifyPropertyChanged(nameof(SelectedBasemap)); SaveSettings(); ScheduleAutoSync(); } } }
    public string SelectedUiTheme { get => _selectedUiTheme; set { if (_selectedUiTheme != value) { _selectedUiTheme = value; NotifyPropertyChanged(nameof(SelectedUiTheme)); SaveSettings(); ScheduleAutoSync(); } } }
    public string SelectedAccentColor { get => _selectedAccentColor; set { if (_selectedAccentColor != value) { _selectedAccentColor = value; NotifyPropertyChanged(nameof(SelectedAccentColor)); SaveSettings(); ScheduleAutoSync(); } } }
    public string Author { get => _author; set { if (_author != value) { _author = value; NotifyPropertyChanged(nameof(Author)); SaveSettings(); ScheduleAutoSync(); } } }
    public string Description { get => _description; set { if (_description != value) { _description = value; NotifyPropertyChanged(nameof(Description)); SaveSettings(); ScheduleAutoSync(); } } }
    public string CloudflareProject { get => _cloudflareProject; set { _cloudflareProject = value; NotifyPropertyChanged(nameof(CloudflareProject)); SaveSettings(); } }
    public string CloudflareToken { get => _cloudflareToken; set { _cloudflareToken = value; NotifyPropertyChanged(nameof(CloudflareToken)); } }
    public string CloudflareAccountId { get => _cloudflareAccountId; set { _cloudflareAccountId = value; NotifyPropertyChanged(nameof(CloudflareAccountId)); SaveSettings(); } }
    public string LocalPort { get => _localPort; set { _localPort = value; NotifyPropertyChanged(nameof(LocalPort)); SaveSettings(); } }
    public bool AutoSyncEnabled
    {
        get => _autoSyncEnabled;
        set
        {
            if (_autoSyncEnabled != value)
            {
                _autoSyncEnabled = value;
                NotifyPropertyChanged(nameof(AutoSyncEnabled));
                SaveSettings();
                if (value) ScheduleAutoSync();
            }
        }
    }

    public bool IsPreviewRunning
    {
        get => _isPreviewRunning;
        set
        {
            if (_isPreviewRunning != value)
            {
                _isPreviewRunning = value;
                NotifyPropertyChanged(nameof(IsPreviewRunning));
                NotifyPropertyChanged(nameof(PreviewButtonText));
            }
        }
    }

    public string PreviewButtonText => IsPreviewRunning ? "Arrêter l'aperçu Wi-Fi" : "Démarrer l'aperçu local & Wi-Fi";
    public string WebGISStatus { get => _webgisStatus; set { _webgisStatus = value; NotifyPropertyChanged(nameof(WebGISStatus)); } }
    public string ShareUrl { get => _shareUrl; set { _shareUrl = value; NotifyPropertyChanged(nameof(ShareUrl)); NotifyPropertyChanged(nameof(HasShareUrl)); } }
    public bool HasShareUrl => !string.IsNullOrWhiteSpace(ShareUrl);
    public string WifiUrl { get => _wifiUrl; set { _wifiUrl = value; NotifyPropertyChanged(nameof(WifiUrl)); NotifyPropertyChanged(nameof(HasWifiUrl)); } }
    public bool HasWifiUrl => !string.IsNullOrWhiteSpace(WifiUrl);

    public async Task RefreshLayersAsync()
    {
        var previousChecked = new Dictionary<string, bool>(StringComparer.OrdinalIgnoreCase);
        bool hadPrevious = Layers.Count > 0;
        foreach (var lyr in Layers)
        {
            previousChecked[lyr.LongName] = lyr.IsSelected;
        }

        string mapTitle = "Aucune carte active";
        var discovered = await QueuedTask.Run(() =>
        {
            var list = new List<LayerItem>();
            var map = MapView.Active?.Map;
            if (map == null) return list;

            mapTitle = map.Name;
            foreach (var lyr in map.GetLayersAsFlattenedList())
            {
                if (lyr is GroupLayer) continue;
                bool isFeature = lyr is FeatureLayer;
                bool isRaster = lyr is RasterLayer;
                if (!isFeature && !isRaster) continue;

                // Exclude basemap children
                if (lyr.Parent?.GetType().Name.Contains("Basemap", StringComparison.OrdinalIgnoreCase) == true) continue;

                string gLbl = "Raster";
                if (lyr is FeatureLayer fl)
                {
                    gLbl = fl.ShapeType switch
                    {
                        esriGeometryType.esriGeometryPoint or esriGeometryType.esriGeometryMultipoint => "Point",
                        esriGeometryType.esriGeometryPolyline => "Ligne",
                        esriGeometryType.esriGeometryPolygon => "Polygone",
                        _ => "Vecteur",
                    };
                }

                string key = GetLayerLongName(lyr);
                bool check = hadPrevious && previousChecked.TryGetValue(key, out bool prev)
                    ? prev
                    : lyr.IsVisible;

                var item = new LayerItem
                {
                    Name = lyr.Name,
                    LongName = key,
                    GeometryLabel = gLbl,
                    IsRaster = isRaster,
                    IsVisibleInMap = lyr.IsVisible,
                    IsSelected = check,
                };
                list.Add(item);
            }
            return list;
        });

        await RunOnUiThread(() =>
        {
            ActiveMapName = mapTitle;
            if (string.IsNullOrWhiteSpace(_mapTitle) && mapTitle != "Aucune carte active")
            {
                _mapTitle = mapTitle;
                NotifyPropertyChanged(nameof(MapTitle));
            }
            Layers.Clear();
            foreach (var item in discovered)
            {
                item.PropertyChanged += (_sender, e) =>
                {
                    if (e.PropertyName == nameof(LayerItem.IsSelected))
                    {
                        UpdateLayerSummary();
                        ScheduleAutoSync();
                    }
                };
                Layers.Add(item);
            }
            UpdateLayerSummary();
        });
    }

    private void SetAllSelection(bool selected, bool onlyVisible)
    {
        foreach (var item in Layers)
        {
            item.IsSelected = onlyVisible ? item.IsVisibleInMap : selected;
        }
        UpdateLayerSummary();
        ScheduleAutoSync();
    }

    private void UpdateLayerSummary()
    {
        int sel = Layers.Count(l => l.IsSelected);
        LayerSummary = $"{sel} / {Layers.Count} couche(s) sélectionnée(s)";
    }

    private static string GetLayerLongName(Layer lyr)
    {
        var parts = new List<string> { lyr.Name };
        var cur = lyr.Parent;
        while (cur is GroupLayer gl)
        {
            parts.Add(gl.Name);
            cur = gl.Parent;
        }
        parts.Reverse();
        return string.Join("\\", parts);
    }

    private List<string> SelectedLayerList(bool includeRasters)
    {
        return Layers
            .Where(l => l.IsSelected && (includeRasters || !l.IsRaster))
            .Select(l => string.IsNullOrWhiteSpace(l.LongName) ? l.Name : l.LongName)
            .ToList();
    }

    private async Task TestGeoServerAsync()
    {
        string url = (GeoServerUrl ?? "").Trim().TrimEnd('/');
        if (url.EndsWith("/rest", StringComparison.OrdinalIgnoreCase))
            url = url[..^5].TrimEnd('/');
        if (string.IsNullOrWhiteSpace(url))
        {
            GeoServerStatus = "Entrez d'abord l'URL GeoServer.";
            return;
        }
        GeoServerStatus = "Test en cours...";
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Get, $"{url}/rest/about/version.json");
            var creds = Convert.ToBase64String(Encoding.UTF8.GetBytes($"{GeoServerUser}:{GeoServerPassword}"));
            req.Headers.Authorization = new AuthenticationHeaderValue("Basic", creds);
            req.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
            using var resp = await SharedHttp.SendAsync(req);
            GeoServerStatus = resp.IsSuccessStatusCode
                ? $"Connecté ({(int)resp.StatusCode} OK)"
                : $"Erreur HTTP {(int)resp.StatusCode}";
        }
        catch (Exception ex)
        {
            GeoServerStatus = $"Échec : {ex.Message}";
        }
    }

    private async Task TestGeoNodeAsync()
    {
        string url = (GeoNodeUrl ?? "").Trim().TrimEnd('/');
        if (url.EndsWith("/api/v2", StringComparison.OrdinalIgnoreCase))
            url = url[..^7].TrimEnd('/');
        if (string.IsNullOrWhiteSpace(url))
        {
            GeoNodeStatus = "Entrez d'abord l'URL GeoNode.";
            return;
        }
        GeoNodeStatus = "Test en cours...";
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Get, $"{url}/api/v2/datasets/?page_size=1");
            if (GeoNodeUseBearer && !string.IsNullOrWhiteSpace(GeoNodeSecret))
            {
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", GeoNodeSecret.Trim());
            }
            else if (!string.IsNullOrWhiteSpace(GeoNodeUser))
            {
                var creds = Convert.ToBase64String(Encoding.UTF8.GetBytes($"{GeoNodeUser}:{GeoNodeSecret}"));
                req.Headers.Authorization = new AuthenticationHeaderValue("Basic", creds);
            }
            using var resp = await SharedHttp.SendAsync(req);
            GeoNodeStatus = resp.IsSuccessStatusCode
                ? "Connecté (API v2 active)"
                : $"Erreur HTTP {(int)resp.StatusCode}";
        }
        catch (Exception ex)
        {
            GeoNodeStatus = $"Échec : {ex.Message}";
        }
    }

    private async Task<List<string>> RunToolboxToolAsync(string toolName, string busyLabel, params object?[] values)
    {
        var toolPath = $"{GeoSyncModule.ToolboxPath}\\{toolName}";
        if (!File.Exists(GeoSyncModule.ToolboxPath))
        {
            throw new FileNotFoundException($"Boîte à outils introuvable : {GeoSyncModule.ToolboxPath}");
        }

        IsWorking = true;
        BusyMessage = busyLabel;
        try
        {
            var args = Geoprocessing.MakeValueArray(values);
            IGPResult result = await Geoprocessing.ExecuteToolAsync(
                toolPath,
                args,
                null,
                null,
                null,
                GPExecuteToolFlags.None
            );
            var msgs = result.Messages?
                .Select(m => (m.Text ?? "").Trim())
                .Where(t => !string.IsNullOrEmpty(t))
                .ToList() ?? new List<string>();
            if (result.IsFailed)
            {
                string err = msgs.LastOrDefault() ?? "Échec d'exécution GeoSync Studio.";
                throw new InvalidOperationException(err);
            }
            return msgs;
        }
        finally
        {
            IsWorking = false;
            BusyMessage = "";
        }
    }

    private async Task ExportWebGISZipAsync()
    {
        var layerList = SelectedLayerList(includeRasters: true);
        if (layerList.Count == 0)
        {
            WebGISStatus = "Cochez au moins une couche à l'étape 2.";
            return;
        }

        var dlg = new SaveFileDialog
        {
            Title = "Exporter la carte WebGIS en archive ZIP",
            Filter = "Archive ZIP (*.zip)|*.zip",
            FileName = "carte_webgis.zip",
        };
        if (dlg.ShowDialog() != true) return;

        WebGISStatus = "Export WebGIS ZIP en cours...";
        try
        {
            var msgs = await RunToolboxToolAsync(
                "ExportWebGISZip",
                "Export des couches & mise en page WebGIS...",
                layerList,
                MapTitle,
                SelectedEngine,
                SelectedBasemap,
                SelectedUiTheme,
                SelectedAccentColor,
                Author,
                Description,
                dlg.FileName,
                true
            );
            WebGISStatus = msgs.LastOrDefault() ?? $"Archive ZIP créée : {Path.GetFileName(dlg.FileName)}";
        }
        catch (Exception ex)
        {
            WebGISStatus = $"Erreur export ZIP : {ex.Message}";
        }
    }

    private async Task ToggleLocalPreviewAsync()
    {
        try
        {
            if (IsPreviewRunning)
            {
                _autoSyncTimer?.Dispose();
                _autoSyncTimer = null;
                _syncPending = false;
                await RunToolboxToolAsync("LocalWifiPreview", "Arrêt du serveur local...", "Arrêter l'aperçu");
                IsPreviewRunning = false;
                ShareUrl = "";
                WifiUrl = "";
                WebGISStatus = "Aperçu local & Wi-Fi arrêté.";
                return;
            }

            var layerList = SelectedLayerList(includeRasters: true);
            if (layerList.Count == 0)
            {
                WebGISStatus = "Cochez au moins une couche à l'étape 2.";
                return;
            }

            if (!int.TryParse((LocalPort ?? "8765").Trim(), out int portNum) || portNum < 80 || portNum > 65535)
                portNum = 8765;

            WebGISStatus = "Démarrage de l'aperçu local & Wi-Fi...";
            var msgs = await RunToolboxToolAsync(
                "LocalWifiPreview",
                "Construction & lancement de l'aperçu local...",
                "Démarrer / Actualiser l'aperçu",
                layerList,
                MapTitle,
                SelectedEngine,
                SelectedBasemap,
                SelectedUiTheme,
                SelectedAccentColor,
                Author,
                Description,
                portNum,
                true
            );

            foreach (var m in msgs)
            {
                if (m.StartsWith("URL locale", StringComparison.OrdinalIgnoreCase) && m.Contains("http"))
                {
                    int i = m.IndexOf("http", StringComparison.OrdinalIgnoreCase);
                    if (i >= 0) ShareUrl = m[i..].Trim();
                }
                else if (m.StartsWith("URL Wi-Fi", StringComparison.OrdinalIgnoreCase) && m.Contains("http"))
                {
                    int i = m.IndexOf("http", StringComparison.OrdinalIgnoreCase);
                    if (i >= 0) WifiUrl = m[i..].Trim();
                }
            }
            IsPreviewRunning = true;
            _lastSyncDoneUtc = DateTime.UtcNow;
            WebGISStatus = $"Aperçu en direct sur :{portNum} (navigateur ouvert)";
        }
        catch (Exception ex)
        {
            WebGISStatus = $"Erreur aperçu local : {ex.Message}";
        }
    }

    private void OnArcGisMapChanged(bool refreshList)
    {
        if (refreshList) _ = RefreshLayersAsync();
        ScheduleAutoSync();
    }

    private void ScheduleAutoSync()
    {
        if (!IsPreviewRunning || !AutoSyncEnabled) return;
        if (_isAutoSyncing)
        {
            _syncPending = true;
            return;
        }
        if ((DateTime.UtcNow - _lastSyncDoneUtc).TotalMilliseconds < 1200) return;

        _autoSyncTimer?.Dispose();
        _autoSyncTimer = new System.Threading.Timer(_state =>
        {
            _ = RunOnUiThread(() => _ = AutoSyncPreviewAsync());
        }, null, 1200, System.Threading.Timeout.Infinite);
    }

    private async Task AutoSyncPreviewAsync()
    {
        if (!IsPreviewRunning || !AutoSyncEnabled || _isAutoSyncing) return;
        if (IsWorking)
        {
            _syncPending = true;
            return;
        }

        var layerList = SelectedLayerList(includeRasters: true);
        if (layerList.Count == 0) return;

        if (!int.TryParse((LocalPort ?? "8765").Trim(), out int portNum) || portNum < 80 || portNum > 65535)
            portNum = 8765;

        _isAutoSyncing = true;
        try
        {
            await RunToolboxToolAsync(
                "LocalWifiPreview",
                "Synchronisation automatique WebGIS...",
                "Démarrer / Actualiser l'aperçu",
                layerList,
                MapTitle,
                SelectedEngine,
                SelectedBasemap,
                SelectedUiTheme,
                SelectedAccentColor,
                Author,
                Description,
                portNum,
                false
            );
            WebGISStatus = $"Synchronisé automatiquement à {DateTime.Now:HH:mm:ss} sur :{portNum}";
        }
        catch (Exception ex)
        {
            WebGISStatus = $"Erreur synchro auto : {ex.Message}";
        }
        finally
        {
            _isAutoSyncing = false;
            _lastSyncDoneUtc = DateTime.UtcNow;
            if (_syncPending && IsPreviewRunning && AutoSyncEnabled)
            {
                _syncPending = false;
                ScheduleAutoSync();
            }
        }
    }

    private async Task DeployCloudflareAsync()
    {
        var layerList = SelectedLayerList(includeRasters: true);
        if (layerList.Count == 0)
        {
            WebGISStatus = "Cochez au moins une couche à l'étape 2.";
            return;
        }
        if (string.IsNullOrWhiteSpace(CloudflareToken))
        {
            WebGISStatus = "Renseignez votre Token API Cloudflare Pages.";
            return;
        }

        WebGISStatus = "Publication Cloudflare Pages 24h/24 en cours...";
        try
        {
            var msgs = await RunToolboxToolAsync(
                "DeployCloudflareWebGIS",
                "Déploiement vers Cloudflare Pages...",
                layerList,
                MapTitle,
                SelectedEngine,
                SelectedBasemap,
                SelectedUiTheme,
                SelectedAccentColor,
                Author,
                Description,
                CloudflareProject,
                CloudflareToken,
                CloudflareAccountId,
                true
            );
            foreach (var m in msgs)
            {
                if (m.Contains("https://", StringComparison.OrdinalIgnoreCase))
                {
                    int i = m.IndexOf("https://", StringComparison.OrdinalIgnoreCase);
                    if (i >= 0) ShareUrl = m[i..].Trim();
                }
            }
            WifiUrl = "";
            WebGISStatus = msgs.LastOrDefault() ?? "Carte en ligne 24h/24.";
        }
        catch (Exception ex)
        {
            WebGISStatus = $"Erreur Cloudflare : {ex.Message}";
        }
    }

    private async Task PublishGeoServerAsync()
    {
        var layerList = SelectedLayerList(includeRasters: true);
        if (layerList.Count == 0)
        {
            PublishStatus = "Cochez au moins une couche à l'étape 2.";
            return;
        }
        if (string.IsNullOrWhiteSpace(GeoServerUrl) || string.IsNullOrWhiteSpace(GeoServerWorkspace))
        {
            PublishStatus = "Configurez GeoServer et le workspace à l'étape 1.";
            return;
        }
        PublishStatus = "Publication vers GeoServer en cours...";
        try
        {
            var msgs = await RunToolboxToolAsync(
                "PublishToGeoServer",
                "Publication GeoPackage / GeoTIFF + SLD vers GeoServer...",
                layerList,
                GeoServerUrl,
                GeoServerUser,
                GeoServerPassword,
                GeoServerWorkspace,
                CreateLayerGroup,
                LayerGroupName
            );
            PublishStatus = msgs.LastOrDefault() ?? "Publication GeoServer terminée.";
        }
        catch (Exception ex)
        {
            PublishStatus = $"Erreur GeoServer : {ex.Message}";
        }
    }

    private async Task PublishGeoNodeAsync()
    {
        var layerList = SelectedLayerList(includeRasters: true);
        if (layerList.Count == 0)
        {
            PublishStatus = "Cochez au moins une couche à l'étape 2.";
            return;
        }
        if (string.IsNullOrWhiteSpace(GeoNodeUrl) || string.IsNullOrWhiteSpace(GeoNodeSecret))
        {
            PublishStatus = "Configurez l'URL et les identifiants GeoNode à l'étape 1.";
            return;
        }
        PublishStatus = "Publication vers GeoNode API v2 en cours...";
        try
        {
            var msgs = await RunToolboxToolAsync(
                "PublishToGeoNode",
                "Envoi vers GeoNode API v2...",
                layerList,
                GeoNodeUrl,
                GeoNodeUser,
                GeoNodeSecret,
                GeoNodeUseBearer,
                GeoNodeAbstract
            );
            PublishStatus = msgs.LastOrDefault() ?? "Publication GeoNode terminée.";
        }
        catch (Exception ex)
        {
            PublishStatus = $"Erreur GeoNode : {ex.Message}";
        }
    }

    private static void OpenUrl(string? url)
    {
        if (string.IsNullOrWhiteSpace(url)) return;
        try
        {
            Process.Start(new ProcessStartInfo { FileName = url.Trim(), UseShellExecute = true });
        }
        catch
        {
            // Ignore shell open error
        }
    }

    private static void CopyText(string? txt)
    {
        if (string.IsNullOrWhiteSpace(txt)) return;
        try { Clipboard.SetText(txt.Trim()); } catch { /* ignore clipboard lock */ }
    }

    private static Task RunOnUiThread(Action action)
    {
        var disp = Application.Current?.Dispatcher;
        if (disp == null || disp.CheckAccess())
        {
            action();
            return Task.CompletedTask;
        }
        return disp.InvokeAsync(action).Task;
    }

    private void LoadSettings()
    {
        try
        {
            if (!File.Exists(SettingsPath)) return;
            var s = JsonSerializer.Deserialize<PersistedSettings>(File.ReadAllText(SettingsPath));
            if (s == null) return;
            _geoServerUrl = s.GeoServerUrl;
            _geoServerUser = s.GeoServerUser;
            _geoServerWorkspace = s.GeoServerWorkspace;
            _geoNodeUrl = s.GeoNodeUrl;
            _geoNodeUser = s.GeoNodeUser;
            _geoNodeUseBearer = s.GeoNodeUseBearer;
            _geoNodeAbstract = s.GeoNodeAbstract;
            _mapTitle = s.MapTitle;
            if (Engines.Contains(s.Engine)) _selectedEngine = s.Engine;
            if (Basemaps.Contains(s.Basemap)) _selectedBasemap = s.Basemap;
            if (UiThemes.Contains(s.UiTheme)) _selectedUiTheme = s.UiTheme;
            if (AccentColors.Contains(s.AccentColor)) _selectedAccentColor = s.AccentColor;
            _author = s.Author;
            _description = s.Description;
            _cloudflareProject = s.CloudflareProject;
            _cloudflareAccountId = s.CloudflareAccountId;
            _localPort = s.LocalPort;
            _autoSyncEnabled = s.AutoSyncEnabled;
        }
        catch
        {
            // Ignore corrupt/missing settings file
        }
    }

    private void SaveSettings()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(SettingsPath)!);
            var payload = new PersistedSettings
            {
                GeoServerUrl = GeoServerUrl,
                GeoServerUser = GeoServerUser,
                GeoServerWorkspace = GeoServerWorkspace,
                GeoNodeUrl = GeoNodeUrl,
                GeoNodeUser = GeoNodeUser,
                GeoNodeUseBearer = GeoNodeUseBearer,
                GeoNodeAbstract = GeoNodeAbstract,
                MapTitle = MapTitle,
                Engine = SelectedEngine,
                Basemap = SelectedBasemap,
                UiTheme = SelectedUiTheme,
                AccentColor = SelectedAccentColor,
                Author = Author,
                Description = Description,
                CloudflareProject = CloudflareProject,
                CloudflareAccountId = CloudflareAccountId,
                LocalPort = LocalPort,
                AutoSyncEnabled = AutoSyncEnabled,
            };
            File.WriteAllText(SettingsPath, JsonSerializer.Serialize(payload, new JsonSerializerOptions { WriteIndented = true }));
        }
        catch
        {
            // Ignore non-fatal settings persistence failures
        }
    }
}
