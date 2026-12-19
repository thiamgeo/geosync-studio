using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;
using System.IO;

namespace GeoSyncStudioArcGIS;

/// <summary>
/// Main ArcGIS Pro Add-In module for GeoSync Studio.
/// </summary>
internal class GeoSyncModule : Module
{
    private static GeoSyncModule? _this;

    public static GeoSyncModule Current =>
        _this ??= (GeoSyncModule)FrameworkApplication.FindModule("GeoSyncStudio_Module");

    public static string InstallDirectory =>
        Path.GetDirectoryName(typeof(GeoSyncModule).Assembly.Location) ?? AppContext.BaseDirectory;

    public static string ToolboxPath =>
        Path.Combine(InstallDirectory, "GeoSyncStudio.pyt");

    public static void ShowDockPane(int? stepIndex = null)
    {
        var pane = FrameworkApplication.DockPaneManager.Find(GeoSyncDockPaneViewModel.DockPaneId);
        if (pane is GeoSyncDockPaneViewModel vm)
        {
            if (stepIndex.HasValue)
            {
                vm.ActiveStepIndex = stepIndex.Value;
            }
            pane.Activate();
            _ = vm.RefreshLayersAsync();
        }
        else
        {
            pane?.Activate();
        }
    }

    protected override bool CanUnload() => true;
}
