using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace GeoSyncStudioArcGIS.Models;

/// <summary>
/// Selectable GIS layer entry displayed in the GeoSync Studio Layers checklist.
/// </summary>
public class LayerItem : INotifyPropertyChanged
{
    private bool _isSelected;

    public string Name { get; set; } = string.Empty;
    public string LongName { get; set; } = string.Empty;
    public string GeometryLabel { get; set; } = "Polygone";
    public bool IsRaster { get; set; }
    public bool IsVisibleInMap { get; set; }

    public string VisibilityTag => IsVisibleInMap ? "Visible" : "Masquée";

    public bool IsSelected
    {
        get => _isSelected;
        set
        {
            if (_isSelected != value)
            {
                _isSelected = value;
                OnPropertyChanged();
            }
        }
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    protected void OnPropertyChanged([CallerMemberName] string? prop = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(prop));
}
