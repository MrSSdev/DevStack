using System.Diagnostics;

namespace DevStack.Widgets;

internal static class DevStackNavigation
{
    internal static string Target(string verb)
    {
        var route = verb switch { "open-new" => "new", "open-projects" => "projects", _ => throw new InvalidOperationException("Unknown route") };
        return "https://" + DevStackPanelAddress.Local + "/#/" + route;
    }

    internal static void Open(string verb)
    {
        // The shared PWA protocol does not identify an effective origin.
        // Let Windows open the exact HTTPS URL rather than guessing an app.
        if (DevStackPanelAddress.InstalledHost() is null) return;
        Process.Start(new ProcessStartInfo { FileName = Target(verb), UseShellExecute = true });
    }
}
