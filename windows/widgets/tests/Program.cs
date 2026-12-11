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
Console.WriteLine("Widget canonical panel enrollment and exact HTTPS navigation: OK");
return SelfTest.Run();
