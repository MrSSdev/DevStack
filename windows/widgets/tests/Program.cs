using DevStack.Widgets;
void Check(bool ok,string message) { if (!ok) throw new Exception(message); }
const string begin="# BEGIN DevStack managed domains\r\n";
const string end="# END DevStack managed domains\r\n";
const string legacy=begin+"127.0.0.1 devstack.test\r\n127.0.0.1 existing.test\r\n"+end;
const string canonical=begin+"127.0.0.1 existing.test\r\n127.0.0.1 devstack.local\r\n127.0.0.1 paperclip.local\r\n"+end;
var host = DevStackPanelAddress.SelectHost(canonical);
Check(host==DevStackPanelAddress.Local,"Canonical managed projection accepts independent project .test aliases");
Check(DevStackPanelAddress.SelectHost(legacy)==null,"Legacy-only enrollment is not available");
Check(DevStackPanelAddress.SelectHost("# empty hosts\n")==null,"Missing enrollment is not available");
Check(DevStackPanelAddress.SelectHost("::1 DEVSTACK.local. # manual conflict\r\n"+canonical)==null,"Unmanaged canonical alias blocks launch");
Check(DevStackPanelAddress.SelectHost(canonical.Replace("127.0.0.1 devstack.local","192.0.2.1 devstack.local"))==null,"Non-loopback managed entry cannot enroll");
Check(DevStackPanelAddress.SelectHost(canonical.Replace("127.0.0.1 devstack.local\r\n",""))==null,"Paperclip alone cannot enroll the DevStack panel");
Check(DevStackPanelAddress.SelectHost(canonical+canonical)==null,"Multiple managed blocks are ambiguous");
Check(DevStackPanelAddress.SelectHost(canonical.Replace(end,""))==null,"Interrupted projection cannot enroll");
Check(DevStackPanelAddress.SelectHost(canonical.Replace("127.0.0.1 devstack.local","127.0.0.1 devstack.local\r\n127.0.0.1 devstack.local"))==null,"Duplicate panel enrollment rejected");
Check(DevStackPanelAddress.SessionEndpoint(host)=="https://devstack.local/api/session","Sole HTTPS probe endpoint");
Check(DevStackPanelAddress.SessionEndpoint("devstack.test")==null,"No legacy panel probe endpoint");
Check(DevStackPanelAddress.SessionEndpoint(null)==null,"Unavailable panel is not probed");
Check(DevStackNavigation.Target("open-projects")=="https://devstack.local/#/projects","Exact projects click, independent of OS PWA registration");
Check(DevStackNavigation.Target("open-new")=="https://devstack.local/#/new","Exact new project click, independent of OS PWA registration");
try { DevStackNavigation.Target("web+devstack://open/new"); throw new Exception("Unsupported widget route accepted"); }
catch (InvalidOperationException) {}
static string PwaManifest(string name, string appId, string protocol = "web+devstack") => $$"""
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10">
  <Identity Name="{{name}}"/>
  <Dependencies><uap10:HostRuntimeDependency Name="Microsoft.MicrosoftEdge.Stable" Publisher="CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US"/></Dependencies>
  <Applications><Application Id="App" uap10:HostId="PWA" uap10:Parameters="--app-id={{appId}}">
    <Extensions><uap:Extension Category="windows.protocol"><uap:Protocol Name="{{protocol}}"/></uap:Extension></Extensions>
  </Application></Applications>
</Package>
""";
static bool Matches(string xml, string name)
{
    using var stream = new MemoryStream(System.Text.Encoding.UTF8.GetBytes(xml));
    return DevStackNavigation.IsCanonicalPwaManifest(stream, name);
}
const string localPkg = "devstack.local-1234ABCD", oldPkg = "devstack.test-1234ABCD";
const string localId = "onaepklmjokdbcpklnlobddmigncphki", oldId = "knlgfgpioblkmdmmnajdhlmkpjoahhmg";
Check(Matches(PwaManifest(localPkg, localId), localPkg), "Canonical published manifest ID matches");
Check(!Matches(PwaManifest(localPkg, oldId), localPkg), "Canonical package name alone is not origin proof");
Check(!Matches(PwaManifest(oldPkg, oldId), oldPkg), "Old PWA cannot take a click");
Check(!Matches(PwaManifest(localPkg, localId, "different"), localPkg), "Protocol must belong to this installed app");
Check(!Matches(PwaManifest(localPkg, localId).Replace("Microsoft.MicrosoftEdge.Stable", "Other"), localPkg),
    "Unexpected Edge runtime fails closed");
Check(!Matches(PwaManifest(localPkg, localId).Replace("--app-id=", "--app-id=wrong --app-id="), localPkg),
    "Ambiguous manifest app identity fails closed");
foreach (var (verb, route) in new[] { ("open-projects", "projects"), ("open-new", "new") })
{
    string? fallback = null;
    await DevStackNavigation.DispatchAsync(verb, uri =>
    {
        Check(uri.OriginalString == "web+devstack://open/" + route, "Exact PWA route");
        return Task.FromResult(true);
    }, value => fallback = value);
    Check(fallback is null, "Successful targeted activation does not open a browser");
    await DevStackNavigation.DispatchAsync(verb, _ => Task.FromResult(false), value => fallback = value);
    Check(fallback == "https://devstack.local/#/" + route, "Unavailable activation falls back to canonical HTTPS only");
}
Console.WriteLine("Widget canonical installed PWA navigation and HTTPS fallback: OK");
return SelfTest.Run();
