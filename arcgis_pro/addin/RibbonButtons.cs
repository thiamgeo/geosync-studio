using ArcGIS.Desktop.Framework.Contracts;
using System.Diagnostics;

namespace GeoSyncStudioArcGIS;

internal class ShowDockPaneButton : Button
{
    protected override void OnClick() => GeoSyncModule.ShowDockPane(null);
}

internal class QuickWebGISButton : Button
{
    protected override void OnClick() => GeoSyncModule.ShowDockPane(3);
}

internal class OpenDocsButton : Button
{
    protected override void OnClick()
    {
        try
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = "https://thiamgeo.github.io/geosync-studio/",
                UseShellExecute = true,
            });
        }
        catch
        {
            // Ignore shell launch error when blocked by OS policy
        }
    }
}
