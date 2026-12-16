<?php
declare(strict_types=1);
require_once __DIR__ . '/../backend/security.php';

function check(bool $ok, string $message): void {
    if (!$ok) { fwrite(STDERR, "FAIL: {$message}\n"); exit(1); }
}
// A stalled receipt lookup must not restart the normal 30 s read timeout.
[$client, $peer] = stream_socket_pair(STREAM_PF_UNIX, STREAM_SOCK_STREAM, 0);
$start = hrtime(true);
try {
    devstack_rpc_exchange($client, 'paperclip_admin_state', ['view' => 'settlement'], $start + 50_000_000);
    check(false, 'A stalled receipt lookup returned success');
} catch (RuntimeException) {
    check(stream_get_meta_data($client)['timed_out'], 'Receipt lookup timed out while reading');
    check(hrtime(true) - $start < 2_000_000_000, 'Receipt lookup exceeded shared Stop budget');
} finally {
    fclose($client);
    fclose($peer);
}
$_SERVER['HTTP_HOST'] = $_SERVER['SERVER_NAME'] = 'devstack.local';
$_SERVER['HTTPS'] = 'on';
devstack_boot(session: false);
check(session_status() === PHP_SESSION_NONE, 'Returning to GitHub settings must not replace the Strict login session');
unset($_SERVER['HTTPS']);
check(devstack_is_panel_origin('https://devstack.local'), 'Exact canonical browser origin accepted');
check(!devstack_is_panel_origin('http://devstack.local'), 'HTTP origin rejected');
check(!devstack_is_panel_origin('https://devstack.local:444'), 'Unexpected port rejected');
check(!devstack_is_panel_origin('https://devstack.test'), 'Retired browser origin rejected');
$_SERVER['SERVER_NAME'] = 'devstack.test';
check(devstack_panel_origin() === null, '.local Host must match the server-selected vhost');
$_SERVER['HTTP_HOST'] = 'devstack.test';
check(devstack_panel_origin() === null, 'Private Runner name is not a browser vhost');
$_SERVER['HTTP_HOST'] = 'paperclip.local';
check(!devstack_is_panel_origin(null) && devstack_panel_origin() === null, 'Paperclip host and absent origin denied');
unset($_SERVER['HTTP_HOST'], $_SERVER['SERVER_NAME']);
$_SESSION = ['csrf' => str_repeat('a', 64)];
check(devstack_csrf_valid(str_repeat('a', 64)), 'Valid token');
check(!devstack_csrf_valid(str_repeat('b', 64)), 'Incorrect token');
check(!devstack_csrf_valid(null), 'Missing token');
check(!devstack_csrf_valid(['not' => 'a token']), 'Non-string token');
$_SESSION = ['authenticated' => true, 'last_seen' => time()];
check(!devstack_is_authenticated(true), 'Unbound session requires fresh login after upgrade');
$_SESSION['password_login'] = str_repeat('a', 64);
check(devstack_password_session_matches(str_repeat('a', 64)), 'Fresh password-bound session');
check(!devstack_password_session_matches(str_repeat('b', 64)), 'Old password-bound session loses ordinary access');
$_SESSION['last_seen'] = time() - 28801;
check(!devstack_is_authenticated(), 'Session expiration');
$modeFile = tempnam(sys_get_temp_dir(), 'devstack-auth-');
check(is_string($modeFile), 'Temporary auth-mode test file');
try {
    file_put_contents($modeFile, "required\n");
    check(devstack_password_required($modeFile), 'Password mode enabled');
    file_put_contents($modeFile, "disabled\n");
    check(!devstack_password_required($modeFile), 'Passwordless mode enabled explicitly');
    file_put_contents($modeFile, "invalid\n");
    check(devstack_password_required($modeFile), 'Invalid mode fails closed');
    unlink($modeFile);
    check(devstack_password_required($modeFile), 'Missing mode fails closed');
    check(devstack_is_authenticated(false), 'Passwordless session bypasses login');
    check(!devstack_is_authenticated(true), 'Password mode rejects expired session');
} finally {
    if (is_file($modeFile)) unlink($modeFile);
}
$authMode = tempnam(sys_get_temp_dir(), 'devstack-engine-auth-');
$engineMode = tempnam(sys_get_temp_dir(), 'devstack-engine-consent-');
check(is_string($authMode) && is_string($engineMode), 'Temporary installer policy files');
try {
    file_put_contents($authMode, "disabled\n");
    unlink($engineMode);
    check(!devstack_engine_access_allowed($authMode, $engineMode), 'Missing consent denies passwordless installers');
    foreach (['invalid', 'deny-passwordless', ''] as $value) {
        file_put_contents($engineMode, $value);
        check(!devstack_engine_access_allowed($authMode, $engineMode), 'Invalid/denied consent blocks installers');
    }
    file_put_contents($engineMode, "allow-passwordless\n");
    check(devstack_engine_access_allowed($authMode, $engineMode), 'Explicit installer consent allows passwordless mode');
    check(!devstack_password_required($authMode), 'Installer consent does not enable authentication');
    unlink($engineMode);
    check(!devstack_engine_access_allowed($authMode, $engineMode), 'Revocation blocks passwordless installers');
    file_put_contents($authMode, "required\n");
    check(devstack_engine_access_allowed($authMode, $engineMode), 'Normal authenticated installer access does not need consent');
    check(!devstack_is_authenticated(true), 'Installer policy does not grant an authenticated session');
} finally {
    if (is_file($authMode)) unlink($authMode);
    if (is_file($engineMode)) unlink($engineMode);
}
$statusRpc = json_decode(devstack_rpc_wire('status', []));
check(is_object($statusRpc), 'RPC request is a JSON object');
check(is_object($statusRpc->data), 'Empty PHP array encoded as JSON object');
check($statusRpc->op === 'status', 'RPC operation is preserved');
$createRpc = json_decode(devstack_rpc_wire('create', ['slug' => 'demo']));
check(is_object($createRpc->data) && $createRpc->data->slug === 'demo', 'Non-empty RPC data is preserved');

$browser = str_repeat('a', 64);
$state = str_repeat('b', 64);
$code = 'synthetic_Code-42';
$callback = DEVSTACK_GITHUB_CALLBACK . '?';
foreach (["code=$code&state=$state", "state=$state&code=$code"] as $query) {
    $payload = devstack_github_callback_payload($callback . $query, $browser);
    check($payload == compact('code', 'state', 'browser'), 'GitHub return includes only the expected challenge fields');
}
foreach ([null, ['unexpected'], '', str_repeat('a', 63), $browser . "\n"] as $invalid) {
    check(devstack_github_callback_payload($callback . "code=$code&state=$state", $invalid) === null,
        'A valid one-time browser cookie is required');
}
foreach (["code=$code", "state=$state", "state=$state&state=$state", "code=$code&state=short",
          "code=$code&state=$state&allow=1", "code=$code&state=$state&code=duplicate",
          "code[]=$code&state=$state", "code=../other&state=$state", "code=$code&state=$state\n"] as $query) {
    check(devstack_github_callback_payload($callback . $query, $browser) === null, 'Unexpected GitHub callback rejected');
}
$revision = str_repeat('c', 64);
$approval = ['slug' => 'demo', 'id' => 'op-' . substr($revision, 0, 32), 'revision' => $revision, 'allow' => false];
$save = ['slug' => 'demo', 'revision' => $revision, 'repositories' => [
    (object)['id' => 10, 'access' => 'read'], (object)['id' => 11, 'access' => 'write'], (object)['id' => 12, 'access' => 'ask'],
]];
foreach ([
    ['status', []], ['connect', []], ['disconnect', ['revision' => str_repeat('c', 32)]],
    ['project', ['slug' => 'demo']], ['approval', $approval], ['approval', ['allow' => true] + $approval],
    ['save', $save], ['save', ['repositories' => []] + $save],
] as [$action, $data]) check(devstack_github_valid_input($action, $data), 'GitHub panel input accepted for ' . $action);
foreach ([
    ['status', ['browser' => $browser]], ['connect', ['browser' => $browser]], ['disconnect', []],
    ['callback', $payload], ['project', ['slug' => '../demo']], ['project', $approval],
    ['approval', ['allow' => 1] + $approval], ['approval', ['revision' => $state] + $approval],
    ['approval', $approval + ['extra' => true]], ['approval', ['id' => $approval['id']]],
    ['save', ['repositories' => (object)[]] + $save], ['save', $save + ['allow' => true]],
] as [$action, $data]) check(!devstack_github_valid_input($action, $data), 'GitHub panel input rejected for ' . $action);
foreach ([
    null, ['id' => 33, 'access' => 'ask'], (object)['id' => 0, 'access' => 'read'],
    (object)['id' => 9007199254740992, 'access' => 'read'], (object)['id' => 10, 'access' => 'write'],
    (object)['id' => 14, 'access' => 'admin'], (object)['id' => 14, 'access' => 'write', 'name' => 'extra'],
] as $invalid) {
    check(!devstack_github_valid_input('save', ['repositories' => [...$save['repositories'], $invalid]] + $save),
        'Malformed or repeated GitHub repository rejected');
}
$passwordChange = static fn(string $next, ?string $confirmation = null, ?string $current = null): array => [
    'current_password' => $current ?? str_repeat('c', 14),
    'new_password' => $next,
    'confirmation' => $confirmation ?? $next,
];
$minimum = str_repeat('n', 8);
check(!devstack_password_change_input($passwordChange(str_repeat('n', 7))), 'Seven new password bytes are rejected');
check(devstack_password_change_input($passwordChange($minimum)), 'Eight new password bytes are accepted');
check(devstack_password_change_input($passwordChange(str_repeat('ą', 4))), 'New password length counts UTF-8 bytes');
check(!devstack_password_change_input($passwordChange($minimum, str_repeat('x', 8))), 'Confirmation must match');
check(!devstack_password_change_input($passwordChange($minimum, $minimum, $minimum)), 'New password must differ');
check(devstack_password_change_input($passwordChange(str_repeat('n', 200))), 'Maximum of 200 bytes is accepted');
check(!devstack_password_change_input($passwordChange(str_repeat('n', 201))), 'Over 200 bytes is rejected');
// First-paint HTML must use the server theme before React renders.
$htmlTemplate = '<html class="__DEVSTACK_THEME_CLASS__"><head><meta name="color-scheme" content="__DEVSTACK_SCHEME__"><meta name="theme-color" content="__DEVSTACK_THEME_COLOR__"></head></html>';
$darkHtml = devstack_theme_html($htmlTemplate, 'dark');
check(str_contains($darkHtml, 'class="dark"'), 'Dark class rendered server-side');
check(str_contains($darkHtml, 'name="color-scheme" content="dark"'), 'Dark native color scheme');
check(str_contains($darkHtml, 'content="#1c2028"'), 'Dark browser theme color');
check(!str_contains($darkHtml, '__DEVSTACK_'), 'No unresolved placeholders in dark HTML');
$lightHtml = devstack_theme_html($htmlTemplate, 'light');
check(str_contains($lightHtml, 'class="light"'), 'Light class rendered server-side');
check(str_contains($lightHtml, 'name="color-scheme" content="light"'), 'Light native color scheme');
check(str_contains($lightHtml, 'content="#f8fafc"'), 'Light browser theme color');
check(str_contains(devstack_theme_html($htmlTemplate, 'unrecognized'), 'class="light"'), 'Unknown theme fails to light');
try {
    devstack_theme_html('<html></html>', 'dark');
    check(false, 'Missing placeholder must fail');
} catch (RuntimeException $e) {
    check(str_contains($e->getMessage(), 'placeholder'), 'Missing placeholder detected');
}
$mailId = str_repeat('A', 22);
check(devstack_mailpit_target('list', []) === ['GET', '/messages?start=0&limit=40', null], 'Mailpit fixed list target');
check(devstack_mailpit_target('list', ['query' => 'from:hello@example.test&limit=500', 'start' => '40'])
    === ['GET', '/search?query=from%3Ahello%40example.test%26limit%3D500&start=40&limit=40', null], 'Mail search is encoded');
check(devstack_mailpit_target('message', ['id' => $mailId]) === ['GET', '/message/' . $mailId, null], 'Fixed message target');
check(devstack_mailpit_target('attachment', ['id' => $mailId, 'part' => '1.2'])
    === ['GET', '/message/' . $mailId . '/part/1.2', null], 'Attachment target');
$delete = devstack_mailpit_target('delete', ['id' => $mailId]);
check($delete[0] === 'DELETE' && json_decode($delete[2], true)['IDs'] === [$mailId], 'Delete exactly one message');
$otherMailId = str_repeat('B', 22);
$many = devstack_mailpit_target('delete-many', ['ids' => [$mailId, $otherMailId, $mailId]]);
check($many[0] === 'DELETE' && $many[1] === '/messages' && json_decode($many[2], true)['IDs'] === [$mailId, $otherMailId], 'Delete selected messages only');
check(devstack_mailpit_target('clear', ['confirmation' => 'delete-all']) === ['DELETE', '/messages', '{"IDs":[]}'], 'Explicit clear target');
foreach ([
    ['clear', []], ['clear', ['confirmation' => true]], ['clear', ['confirmation' => 'delete-all', 'id' => $mailId]],
    ['delete-many', []], ['delete-many', ['ids' => []]], ['delete-many', ['ids' => ['latest']]],
    ['delete-many', ['ids' => array_fill(0, 41, $mailId)]], ['delete-many', ['ids' => [$mailId], 'confirmation' => 'delete-all']],
    ['delete', []], ['delete', ['id' => 'latest']], ['delete', ['id' => [$mailId]]],
    ['message', ['id' => '../messages']], ['message', ['id' => 'http://evil.test']],
    ['attachment', ['id' => $mailId, 'part' => '../raw']],
    ['list', ['start' => '1&limit=500']], ['list', ['query' => ['bad']]],
    ['list', ['start' => '501']], ['send', ['id' => $mailId]],
] as [$operation, $data]) {
    try {
        devstack_mailpit_target($operation, $data);
        check(false, 'Unsafe Mailpit target rejected');
    } catch (InvalidArgumentException $e) {
        check(true, 'Unsafe Mailpit target rejected');
    }
}
echo "PHP session/CSRF and Mailpit target tests: OK\n";
