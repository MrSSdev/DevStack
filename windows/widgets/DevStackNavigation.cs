using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Xml;
using System.Xml.Linq;

namespace DevStack.Widgets;

internal static class DevStackNavigation
{
    private const string Scheme = "web+devstack";
    private const string EdgePublisher = "CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US";
    private static readonly XNamespace Appx = "http://schemas.microsoft.com/appx/manifest/foundation/windows10";
    private static readonly XNamespace Uap10 = "http://schemas.microsoft.com/appx/manifest/uap/windows10/10";
    private static readonly string CanonicalAppId = ChromiumAppId("https://" + DevStackPanelAddress.Local + "/");

    private static string Route(string verb) => verb switch
    {
        "open-new" => "new",
        "open-projects" => "projects",
        _ => throw new InvalidOperationException("Unknown route")
    };

    internal static string Target(string verb) =>
        "https://" + DevStackPanelAddress.Local + "/#/" + Route(verb);

    internal static Task OpenAsync(string verb)
    {
        if (DevStackPanelAddress.InstalledHost() is null) return Task.CompletedTask;
        return DispatchAsync(verb, TryOpenPwaAsync, url =>
        {
            using var process = Process.Start(new ProcessStartInfo { FileName = url, UseShellExecute = true });
        });
    }

    internal static async Task DispatchAsync(string verb, Func<Uri, Task<bool>> tryOpenPwa, Action<string> openBrowser)
    {
        var fallback = Target(verb);
        if (!await tryOpenPwa(new Uri(Scheme + "://open/" + Route(verb))))
            openBrowser(fallback);
    }

    // Chromium web app IDs use the first 16 bytes of double SHA256 of the
    // resolved manifest ID, encoding each nibble as a-p rather than 0-f.
    // The DevStack manifest id is "/" at the fixed canonical HTTPS origin.
    private static string ChromiumAppId(string manifestId)
    {
        var hash = SHA256.HashData(SHA256.HashData(Encoding.UTF8.GetBytes(manifestId)));
        var id = new char[32];
        for (int i = 0; i < 16; i++)
        {
            id[2 * i] = (char)('a' + (hash[i] >> 4));
            id[2 * i + 1] = (char)('a' + (hash[i] & 15));
        }
        return new string(id);
    }

    internal static bool IsCanonicalPwaManifest(Stream manifest, string packageName)
    {
        // The name is only a quick filter, not evidence of origin.
        if (!Regex.IsMatch(packageName, @"\A" + Regex.Escape(DevStackPanelAddress.Local) + @"-[A-Fa-f0-9]{8}\z",
            RegexOptions.CultureInvariant)) return false;
        using var reader = XmlReader.Create(manifest, new XmlReaderSettings
        {
            DtdProcessing = DtdProcessing.Prohibit,
            XmlResolver = null,
            MaxCharactersInDocument = 65536
        });
        var root = XDocument.Load(reader).Root;
        if (root?.Name != Appx + "Package" ||
            (string?)root.Element(Appx + "Identity")?.Attribute("Name") != packageName) return false;
        var edgeHost = root.Element(Appx + "Dependencies")?.Elements(Uap10 + "HostRuntimeDependency")
            .Any(d => (string?)d.Attribute("Name") == "Microsoft.MicrosoftEdge.Stable" &&
                      (string?)d.Attribute("Publisher") == EdgePublisher) == true;
        var apps = root.Element(Appx + "Applications")?.Elements(Appx + "Application").Take(2).ToArray();
        if (!edgeHost || apps?.Length != 1 || (string?)apps[0].Attribute(Uap10 + "HostId") != "PWA") return false;
        var app = apps[0];
        var tokens = ((string?)app.Attribute(Uap10 + "Parameters") ?? "")
            .Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        if (tokens.Count(t => t.StartsWith("--app-id", StringComparison.Ordinal)) != 1 ||
            !tokens.Contains("--app-id=" + CanonicalAppId)) return false;
        return app.Descendants().Any(e => e.Name.LocalName == "Extension" &&
            (string?)e.Attribute("Category") == "windows.protocol" &&
            e.Elements().Any(p => p.Name.LocalName == "Protocol" && (string?)p.Attribute("Name") == Scheme));
    }

#if WINDOWS
    private static async Task<bool> TryOpenPwaAsync(Uri uri)
    {
        if (!OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22621)) return false;
        // Inspect only current-user package metadata, verify the canonical
        // AppX origin identity and activate that PFN explicitly. Never ask
        // the shell for the default (which could be the retired .test app).
        try
        {
            var packages = new Windows.Management.Deployment.PackageManager().FindPackagesForUser(string.Empty);
            var candidates = new HashSet<string>(StringComparer.Ordinal);
            foreach (var package in packages)
            {
                if (!package.Id.Name.StartsWith(DevStackPanelAddress.Local + "-", StringComparison.Ordinal)) continue;
                try
                {
                    using var manifest = File.OpenRead(Path.Combine(package.InstalledLocation.Path, "AppxManifest.xml"));
                    if (IsCanonicalPwaManifest(manifest, package.Id.Name))
                        candidates.Add(package.Id.FamilyName);
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException or XmlException or InvalidOperationException)
                {
                    // Unknown package metadata is not authority to launch it.
                }
            }
            if (candidates.Count != 1) return false;
            var target = candidates.Single();
            if (string.IsNullOrWhiteSpace(target)) return false;
            if (await Windows.System.Launcher.QueryUriSupportAsync(uri, Windows.System.LaunchQuerySupportType.Uri, target)
                != Windows.System.LaunchQuerySupportStatus.Available) return false;
            var options = new Windows.System.LauncherOptions { TargetApplicationPackageFamilyName = target };
            return await Windows.System.Launcher.LaunchUriAsync(uri, options, new Windows.Foundation.Collections.ValueSet());
        }
        catch (Exception error) when (error is COMException or InvalidOperationException or UnauthorizedAccessException)
        {
            return false;
        }
    }
#else
    private static Task<bool> TryOpenPwaAsync(Uri uri) => Task.FromResult(false);
#endif
}
