using System.Text;
using System.Text.RegularExpressions;

namespace DevStack.Widgets;

internal static class DevStackPanelAddress
{
    internal const string Local = "devstack.local";
    private const string Begin = "# BEGIN DevStack managed domains";
    private const string End = "# END DevStack managed domains";
    private static readonly Regex ManagedRow = new(
        @"\A127\.0\.0\.1 (?:[a-z][a-z0-9-]{0,39}\.test|devstack\.local|paperclip\.local)\z",
        RegexOptions.CultureInvariant);

    // Reuse the already protected projection of the Linux inventory. Only
    // an exact managed IPv4 loopback row enrolls the new panel address.
    // Missing or corrupt enrollment provides no panel endpoint.
    internal static string? SelectHost(string contents)
    {
        if (contents.Length > 1024 * 1024 || contents.Contains('\0')) return null;
        bool inBlock = false, began = false, enrolled = false;
        foreach (var row in contents.Split('\n'))
        {
            var line = row.TrimEnd('\r');
            if (line.Trim() == Begin)
            {
                if (began) return null;
                began = inBlock = true;
            }
            else if (line.Trim() == End)
            {
                if (!inBlock) return null;
                inBlock = false;
            }
            else if (inBlock)
            {
                if (string.IsNullOrWhiteSpace(line)) continue;
                if (!ManagedRow.IsMatch(line)) return null;
                if (line == "127.0.0.1 " + Local)
                {
                    if (enrolled) return null;
                    enrolled = true;
                }
            }
            else
            {
                // A manual canonical entry (including a case-insensitive
                // alias) is not evidence of this installation's enrollment.
                var record = line.Split('#', 2)[0].Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
                if (record.Skip(1).Any(name => string.Equals(name.TrimEnd('.'), Local, StringComparison.OrdinalIgnoreCase)))
                    return null;
            }
        }
        return !inBlock && enrolled ? Local : null;
    }

    internal static string? InstalledHost()
    {
        if (!OperatingSystem.IsWindows()) return null;
        try
        {
            var path = Path.Combine(Environment.SystemDirectory, "drivers", "etc", "hosts");
            using var stream = File.OpenRead(path);
            if (stream.Length > 1024 * 1024) return null;
            using var bytes = new MemoryStream();
            var buffer = new byte[4096];
            for (int n; (n = stream.Read(buffer)) != 0;)
            {
                if (bytes.Length + n > 1024 * 1024) return null;
                bytes.Write(buffer, 0, n);
            }
            return SelectHost(Encoding.UTF8.GetString(bytes.ToArray()).TrimStart('\uFEFF'));
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return null; }
    }

    internal static bool IsAllowed(string? host) => host == Local;

    internal static string? SessionEndpoint(string? host) =>
        IsAllowed(host) ? "https://" + host + "/api/session" : null;
}
