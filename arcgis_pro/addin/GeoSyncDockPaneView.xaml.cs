using System.Windows;
using System.Windows.Controls;

namespace GeoSyncStudioArcGIS;

public partial class GeoSyncDockPaneView : UserControl
{
    public GeoSyncDockPaneView()
    {
        InitializeComponent();
    }

    private void GeoServerPasswordBox_PasswordChanged(object sender, RoutedEventArgs e)
    {
        if (DataContext is GeoSyncDockPaneViewModel vm && sender is PasswordBox pb)
            vm.GeoServerPassword = pb.Password;
    }

    private void GeoNodePasswordBox_PasswordChanged(object sender, RoutedEventArgs e)
    {
        if (DataContext is GeoSyncDockPaneViewModel vm && sender is PasswordBox pb)
            vm.GeoNodeSecret = pb.Password;
    }

    private void CloudflareTokenBox_PasswordChanged(object sender, RoutedEventArgs e)
    {
        if (DataContext is GeoSyncDockPaneViewModel vm && sender is PasswordBox pb)
            vm.CloudflareToken = pb.Password;
    }
}
