<?php
declare(strict_types=1);
require_once __DIR__ . '/../security.php';
require_once __DIR__ . '/../notifications.php';
require_once __DIR__ . '/../paperclip-admin.php';
require_once __DIR__ . '/../versions.php';

$path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
$path = is_string($path) ? rtrim($path, '/') ?: '/' : '/';
$method = strtoupper((string)($_SERVER['REQUEST_METHOD'] ?? 'GET'));

// A cross-site return can omit the Strict session on both the callback
// and its redirect. Neither response should replace the panel's cookie.
$githubCallback = $method === 'GET' && $path === DEVSTACK_GITHUB_CALLBACK;
devstack_boot(session: str_starts_with($path, '/api/') && !$githubCallback);
if ($githubCallback) {
    devstack_github_cookie(null);
    try {
        $payload = devstack_github_callback_payload($_SERVER['REQUEST_URI'], $_COOKIE[DEVSTACK_GITHUB_COOKIE] ?? null);
        if ($payload !== null) devstack_rpc('github_service', ['action' => 'callback', 'payload' => $payload]);
    } catch (Throwable) {
        // Never log a conversion code or include it in a UI response.
    }
    header('Location: /#/github', true, 303);
    exit;
}

if (!str_starts_with($path, '/api/')) {
    if ($method !== 'GET' || !is_file(__DIR__ . '/index.html')) {
        http_response_code(503);
        exit('Frontend assets are not built. See installation guide.');
    }
    // Render the saved theme into <html> before any stylesheet or React loads.
    // The helper owns the preference file; PHP never gets filesystem access to root-only state.
    $html = file_get_contents(__DIR__ . '/index.html');
    if (!is_string($html)) {
        http_response_code(503);
        exit('Frontend assets are not readable.');
    }
    $theme = 'light';
    try {
        $preferences = devstack_rpc('get_preferences', []);
        if (($preferences['theme'] ?? null) === 'dark') {
            $theme = 'dark';
        }
    } catch (Throwable $e) {
        // Keep the page usable if the helper is temporarily unavailable.
        error_log('DevStack theme bootstrap: ' . $e->getMessage());
    }
    $core = devstack_version_record(__DIR__ . '/../core-release.json');
    if ($core !== null && devstack_core_version($core, hash('sha256', $html))['version'] !== null) {
        header('X-DevStack-Core: ' . hash('sha256', $core));
        if (($_SERVER['DEVSTACK_GITHUB_CALLBACK_PRIVATE'] ?? null) === '1') {
            header('X-DevStack-GitHub-Callback: private-v1');
        }
    }
    header('Content-Type: text/html; charset=utf-8');
    echo devstack_theme_html($html, $theme);
    exit;
}

if ($method === 'GET' && $path === '/api/session') {
    devstack_json(200, ['ok' => true, 'authenticated' => devstack_is_authenticated(), 'password_required' => devstack_password_required(), 'csrf' => $_SESSION['csrf']]);
}
if ($method === 'POST') {
    $origin = $_SERVER['HTTP_ORIGIN'] ?? null;
    if ($origin !== null && !devstack_is_panel_origin($origin)) {
        devstack_json(403, ['ok' => false, 'error' => 'Nieprawidłowe pochodzenie żądania.']);
    }
    $token = $_SERVER['HTTP_X_CSRF_TOKEN'] ?? null;
    // Beacon cannot set a custom header. Accept the same session-bound
    // CSRF token in the small JSON body ONLY for the leave endpoint and
    // only with an explicit, exact same-origin POST. All other routes and
    // normal header requests retain the existing CSRF checks.
    if ($path === '/api/notifications/leave' && $token === null &&
        devstack_is_panel_origin($origin) &&
        strtolower(trim(explode(';', (string)($_SERVER['CONTENT_TYPE'] ?? ''))[0])) === 'application/json') {
        $body = devstack_body();
        if (count($body)===2 && array_key_exists('client',$body)) $token = $body['csrf'] ?? null;
    }
    if (!devstack_csrf_valid($token)) {
        devstack_json(403, ['ok' => false, 'error' => 'Nieprawidłowy token CSRF. Odśwież stronę.']);
    }
    if ($path === '/api/paperclip/admin/recover-owner' || $path === '/api/paperclip/admin/organizations' ||
        $path === '/api/paperclip/admin/panel' || $path === '/api/paperclip/admin/agent-setup' || $path === '/api/admin/change-password' ||
        $path === '/api/projects/database-owner' || str_starts_with($path, '/api/github/')) {
        if (($_SERVER['REQUEST_URI'] ?? '') !== $path || !devstack_is_panel_origin($origin)) {
            devstack_json(403, ['ok' => false, 'error' => 'Wymagane lokalne żądanie z panelu DevStack.']);
        }
        if (strtolower(trim(explode(';', (string)($_SERVER['CONTENT_TYPE'] ?? ''))[0])) !== 'application/json') {
            devstack_json(415, ['ok' => false, 'error' => 'Oczekiwano żądania JSON.']);
        }
    }
    $body ??= devstack_body();
    if ($path === '/api/login') {
        if (!devstack_password_required()) {
            devstack_json(200, ['ok' => true, 'authenticated' => true, 'password_required' => false, 'csrf' => $_SESSION['csrf']]);
        }
        if (!devstack_login_limit()) {
            devstack_json(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
        }
        $password = $body['password'] ?? null;
        // A concurrent policy or password change must require a fresh login.
        $binding = devstack_login_binding();
        if ($binding === null || !is_string($password) || strlen($password) > 300 ||
            !devstack_password_valid($password) || $binding !== devstack_login_binding()) {
            devstack_login_limit(failure: true);
            devstack_json(401, ['ok' => false, 'error' => 'Nieprawidłowe hasło.']);
        }
        devstack_login_limit(reset: true);
        session_regenerate_id(true);
        $_SESSION['authenticated'] = true;
        $_SESSION['password_login'] = $binding;
        $_SESSION['last_seen'] = time();
        $_SESSION['csrf'] = bin2hex(random_bytes(32));
        devstack_json(200, ['ok' => true, 'authenticated' => true, 'csrf' => $_SESSION['csrf']]);
    }
    if ($path === '/api/logout') {
        if (!devstack_password_required()) {
            devstack_json(403, ['ok' => false, 'error' => 'W trybie bez hasła wylogowanie nie ma zastosowania.']);
        }
        try { $notices=new DevStackNotices(); $notices->leave(DevStackNotices::client($_SERVER['HTTP_X_DEVSTACK_CLIENT']??null)); $notices->unsubscribe(); } catch (Throwable) {}
        $_SESSION = [];
        session_regenerate_id(true);
        $_SESSION['csrf'] = bin2hex(random_bytes(32));
        devstack_json(200, ['ok' => true, 'authenticated' => false, 'csrf' => $_SESSION['csrf']]);
    }
}
if (!devstack_is_authenticated()) {
    devstack_json(401, ['ok' => false, 'error' => 'Zaloguj się do DevStack.']);
}
$_SESSION['last_seen'] = time();

// No authenticated POST is executed until it is classified as a journal
// operation or an explicit local exception. All responses below pass through
// one boundary; a new registered operation cannot forget its journal call.
if ($method === 'POST' && DevStackNotices::postPolicy($path)===null) {
    devstack_json(404, ['ok' => false, 'error' => 'Nieznana operacja API.']);
}
if ($method === 'POST' && $path === '/api/admin/change-password') {
    devstack_change_panel_password($body);
}
if ($method === 'POST' && $path === '/api/projects/database-owner') {
    // Keep both passwords out of the notification closure and error responses.
    try {
        devstack_project_database_owner($body, $origin);
    } catch (Throwable) {
        devstack_json(503, ['ok' => false, 'error' => 'Nie potwierdzono zmiany dostępu do bazy.']);
    }
}
if ($method === 'POST' && $path === '/api/paperclip/admin/recover-owner') {
    // Separate secret-bearing path: never capture the body in the ordinary
    // notification closure or emit exception details to logs/browser.
    try {
        devstack_paperclip_recover_owner($body, $origin, 'devstack_json');
    } catch (Throwable) {
        devstack_json(503, ['ok' => false, 'error' => 'Nie potwierdzono odzyskania konta Paperclip.']);
    }
}
if ($method === 'POST' && $path === '/api/paperclip/admin/panel') {
    // An API key must never be captured by the notification closure.
    try {
        devstack_paperclip_panel($body, $origin, 'devstack_json');
    } catch (Throwable) {
        devstack_json(503, ['ok' => false, 'error' => 'Nie potwierdzono operacji Paperclip.']);
    }
}
$body ??= [];
$respond = static function(int $status, array $value, bool $executionFailed = false) use ($method,$path,$body): never {
    devstack_json($status,$method==='POST'
        ? devstack_operation_response($path,$body,$status,$value,$executionFailed)
        : $value);
};

// Authenticated route dispatch (guarded by notification policy).
try {
    if ($method === 'GET' && $path === '/api/github') {
        devstack_github('status', [], $respond);
    }
    if ($method === 'GET' && preg_match('~^/api/github/project/([a-z][a-z0-9-]{1,39})$~D', $path, $match)) {
        devstack_github('project', ['slug' => $match[1]], $respond);
    }
    if ($method === 'POST' && $path === '/api/github/connect') {
        devstack_github('connect', $body, $respond);
    }
    if ($method === 'POST' && $path === '/api/github/disconnect') {
        devstack_github('disconnect', $body, $respond);
    }
    if ($method === 'POST' && $path === '/api/github/project') {
        devstack_github('save', $body, $respond);
    }
    if ($method === 'POST' && $path === '/api/github/approval') {
        devstack_github('approval', $body, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/agent-setup') {
        devstack_paperclip_agent_setup($body, $origin, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/add-qwen') {
        devstack_paperclip_add_qwen($body, $origin, $respond);
    }
    if ($method === 'GET' && $path === '/api/paperclip/admin/organizations') {
        devstack_paperclip_organizations(null, $_SERVER['HTTP_ORIGIN'] ?? null, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/organizations') {
        devstack_paperclip_organizations($body, $origin, $respond);
    }
    if ($method === 'GET' && $path === '/api/paperclip/admin/projects') {
        if (!devstack_ai_admin()) $respond(403, ['ok' => false, 'error' => 'Zaloguj się hasłem administratora.']);
        session_write_close();
        $query = array_intersect_key($_GET, ['slug' => true, 'company' => true]);
        $respond(200, ['ok' => true, 'result' => devstack_rpc('paperclip_admin_projects', $query)]);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/projects') {
        if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
            $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
        }
        session_write_close();
        $action = $body['action'] ?? null;
        if (!in_array($action, ['connect', 'confirm', 'share', 'revoke', 'unlink'], true)) {
            $respond(422, ['ok' => false, 'error' => 'Nieznana operacja Paperclip.']);
        }
        $result = devstack_rpc('paperclip_admin_projects', $body);
        $state = $result['state'] ?? null;
        if (($action === 'connect' && $state === 'approval') ||
            ($action === 'confirm' && $state === 'confirmed') ||
            ($state === 'confirmed' && ($result['action'] ?? null) === $action &&
             ($result['project_id'] ?? null) === ($body['project_id'] ?? null))) {
            $respond(200, ['ok' => true, 'result' => $result]);
        }
        $error = match ($state) {
            'denied', 'connect' => 'Wymagane połączenie z kontem właściciela Paperclip.',
            'duplicate' => 'Ten projekt Paperclip ma już inne powiązanie.',
            'unsupported', 'ineligible' => 'Projekt lub wybrane usługi nie są gotowe.',
            'blocked' => 'Dokończ aktywną sesję lub sprawdź lokalną blokadę.',
            'stale' => 'Konfiguracja lub lista projektów uległa zmianie. Sprawdź aktualne dane.',
            default => 'Nie potwierdzono operacji. Sprawdź stan projektu przed ponowieniem.',
        };
        $respond($state === 'stale' ? 409 : 503, ['ok' => false, 'error' => $error], true);
    }
    if ($method === 'GET' && $path === '/api/paperclip/admin/state') {
        devstack_paperclip_read($respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/stop') {
        devstack_paperclip_stop($body, $origin, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/maintenance') {
        devstack_paperclip_maintenance($body, $origin, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/mapping') {
        devstack_paperclip_mapping($body, $origin, $respond);
    }
    if ($method === 'POST' && $path === '/api/paperclip/admin/access') {
        devstack_paperclip_access($body, $origin, $respond);
    }
    if ($method === 'GET' && $path === '/api/qwen') {
        if (!devstack_ai_admin()) $respond(403, ['ok' => false, 'error' => 'Zaloguj się hasłem administratora.']);
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('qwen', [])]);
    }
    if ($method === 'POST' && $path === '/api/qwen') {
        if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
            $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
        }
        $valid = match ($body['action'] ?? null) {
            'stop' => count($body) === 1,
            'start', 'remove' => count($body) === 2 && devstack_paperclip_organization_revision($body['id'] ?? null),
            'add' => count($body) === 4 && devstack_paperclip_organization_revision($body['revision'] ?? null)
                && is_string($body['name'] ?? null) && mb_strlen($body['name']) <= 80
                && is_string($body['model'] ?? null) && strlen($body['model']) <= 160,
            default => false,
        };
        if (!$valid) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowa operacja llama.cpp.']);
        }
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('qwen', $body)]);
    }
    if ($method === 'GET' && $path === '/api/ai/state') {
        $admin = devstack_ai_admin();
        session_write_close();
        $state = $admin ? devstack_rpc('ai_state', []) : [
            'agents' => [], 'admin' => false, 'sessions' => [], 'projects' => [],
            'availability' => devstack_rpc('ai_availability', []),
        ];
        $respond(200, ['ok' => true, 'result' => $state]);
    }
    if ($method === 'POST' && in_array($path, ['/api/ai/profile', '/api/ai/stop'], true)) {
        if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
            $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
        }
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('ai_' . basename($path), $body)]);
    }
    if ($method === 'GET' && $path === '/api/versions') {
        $respond(200, ['ok' => true, 'result' => [
            'core' => devstack_core_version(devstack_version_record(__DIR__ . '/../core-release.json'),
                @hash_file('sha256', __DIR__ . '/index.html')),
            'widgets' => devstack_widgets_version(devstack_version_record('/run/devstack/windows-widgets.json'), time()),
        ]]);
    }
    if ($method === 'GET' && ($path === '/api/ca/info' || $path === '/api/ca')) {
        // The user must already be authenticated; this is the public CA cert,
        // NOT the private signing key. Windows trust is never changed here.
        $ca = devstack_rpc('public_ca_certificate', []);
        if ($path === '/api/ca/info') {
            $respond(200, ['ok' => true, 'result' => ['sha256' => $ca['sha256']]]);
        }
        $pem = $ca['pem'] ?? null;
        if (!is_string($pem) || strlen($pem) > 16384 ||
            !str_starts_with($pem, "-----BEGIN CERTIFICATE-----\n")) {
            throw new RuntimeException('Brak poprawnego publicznego certyfikatu CA.');
        }
        header('Content-Type: application/pkix-cert');
        header('Content-Disposition: attachment; filename="devstack-rootCA.cer"');
        header('Content-Length: ' . strlen($pem));
        echo $pem;
        exit;
    }
    if ($method === 'POST' && $path === '/api/ca/wsl') {
        if (count($body) !== 0) {
            throw new InvalidArgumentException('Ta operacja nie przyjmuje parametrów.');
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('install_wsl_ca', [])]);
    }
    if ($method === 'GET' && $path === '/api/services/status') {
        // Authentication and the session timestamp were checked above.
        // The fast read must not hold the PHP session lock across systemd RPC.
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('service_status', [])]);
    }
    if ($method === 'GET' && $path === '/api/extensions/project-cards') {
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('extension_project_cards', ['slot' => 'project-create'])]);
    }
    if ($method === 'GET' && preg_match('~^/api/extensions/project-cards/([a-z][a-z0-9-]{1,39})$~D', $path, $match)) {
        session_write_close();
        $respond(200, ['ok' => true, 'result' => devstack_rpc('extension_project_cards', ['slug' => $match[1]])]);
    }
    if ($method === 'GET' && preg_match('~^/api/extensions/project-summary/([a-z][a-z0-9-]{1,39})$~D', $path, $match)) {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('extension_summary', ['slug' => $match[1]])]);
    }
    if ($method === 'GET' && $path === '/api/extensions') {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('extension_navigation', [])]);
    }
    if ($method === 'GET' && preg_match('~^/api/extensions/([a-z][a-z0-9-]{0,39})(?:/(projects|instructions)(?:/([a-z][a-z0-9-]{0,39}))?)?$~D', $path, $match)) {
        $data = ['extension' => $match[1]];
        $resource = $match[2] ?? '';
        if ($resource === 'instructions' && isset($match[3])) {
            $data['instruction'] = $match[3];
            if (isset($_GET['project']) || isset($_GET['card'])) {
                $projectId = $_GET['project'] ?? '';
                $card = $_GET['card'] ?? '';
                if (!is_string($projectId) || !preg_match('~^[0-9a-f]{32}$~D', $projectId) ||
                    !is_string($card) || !preg_match('~^[a-z][a-z0-9-]{0,39}$~D', $card)) {
                    throw new InvalidArgumentException('Nieprawidłowy kontekst instrukcji.');
                }
                $data['project'] = $projectId;
                $data['card'] = $card;
            }
            $operation = 'extension_preview';
        } elseif ($resource === 'projects' && !isset($match[3])) {
            $offset = $_GET['offset'] ?? '0';
            if (!is_string($offset) || !preg_match('~^[0-9]{1,6}$~D', $offset)) {
                throw new InvalidArgumentException('Nieprawidłowa strona projektów.');
            }
            $data['offset'] = (int) $offset;
            $operation = 'extension_projects';
        } elseif ($resource === '') {
            $operation = 'extension_detail';
        } else {
            throw new InvalidArgumentException('Nieznany zasób rozszerzenia.');
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc($operation, $data)]);
    }
    if ($method === 'POST' && $path === '/api/extensions/instructions') {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('extension_operation', $body)]);
    }
    if ($method === 'GET' && $path === '/api/state') {
        $state=devstack_rpc('status', []);
        try {
            $notices=new DevStackNotices();
            $client=DevStackNotices::client($_SERVER['HTTP_X_DEVSTACK_CLIENT']??null);
            $state['engine_notice']=$notices->observeJob(is_array($state['engine_job']??null)?$state['engine_job']:null,$client);
        } catch (Throwable) { error_log('DevStack notification journal unavailable.'); }
        $respond(200, ['ok' => true, 'result' => $state]);
    }
    if ($method === 'POST' && $path === '/api/notifications/poll') {
        $client=DevStackNotices::client($body['client']??null);
        if ($client==='') throw new InvalidArgumentException('Nieprawidłowy klient powiadomień.');
        $store=new DevStackNotices();
        $respond(200,['ok'=>true,'result'=>$store->poll($client,true,$body['opened']??null,$body['retired']??[])]);
    }
    if ($method === 'POST' && $path === '/api/notifications/leave') {
        $client=DevStackNotices::client($body['client']??null);
        if ($client==='') throw new InvalidArgumentException('Nieprawidłowy klient powiadomień.');
        (new DevStackNotices())->leave($client);
        $respond(200,['ok'=>true,'result'=>[]]);
    }
    if ($method === 'POST' && $path === '/api/notifications/ack') {
        (new DevStackNotices())->acknowledge(is_string($body['id']??null)?$body['id']:'',DevStackNotices::client($body['client']??null));
        $respond(200,['ok'=>true,'result'=>[]]);
    }
    if ($method === 'POST' && $path === '/api/notifications/manage') {
        $action=$body['action']??null;
        if (!is_string($action)) throw new InvalidArgumentException('Nieznana operacja.');
        (new DevStackNotices())->mutate($action,$body['id']??null);
        $respond(200,['ok'=>true,'result'=>[]]);
    }
    if ($method === 'POST' && $path === '/api/notifications/categories') {
        (new DevStackNotices())->setCategories($body['categories']??null);
        $respond(200,['ok'=>true,'result'=>[]]);
    }
    if ($method === 'POST' && in_array($path, ['/api/notifications/push-key','/api/notifications/subscribe'], true)) {
        $respond(410,['ok'=>false,'error'=>'Web Push został wycofany. DevStack korzysta z lokalnych powiadomień Windows.']);
    }
    if ($method === 'POST' && $path === '/api/notifications/unsubscribe') {
        (new DevStackNotices())->unsubscribe();
        $respond(200,['ok'=>true,'result'=>[]]);
    }
    // These routes run after the existing session and POST CSRF checks.
    // JSON and attachments retain the ordinary non-frameable policy. Only
    // the dedicated preview response is frameable, with an opaque sandbox.
    if ($method === 'GET' && $path === '/api/mail/messages') {
        $respond(200, ['ok' => true, 'result' => devstack_mailpit_request('list', $_GET)]);
    }
    if ($method === 'GET' && preg_match('~^/api/mail/message/([A-Za-z0-9]{22})/preview$~D', $path, $mailMatch)) {
        require_once __DIR__ . '/../mail-preview.php';
        $externalImages = ($_GET['images'] ?? null) === '1';
        // Release the PHP session lock before reading optional inline parts.
        session_write_close();
        try {
            $id = $mailMatch[1];
            $message = devstack_mailpit_request('message', ['id' => $id]);
            if (!is_array($message) || ($message['ID'] ?? null) !== $id || !is_string($message['HTML'] ?? null)) {
                throw new RuntimeException('Brak podglądu HTML.');
            }
            $parts = array_merge(is_array($message['Inline'] ?? null) ? $message['Inline'] : [],
                is_array($message['Attachments'] ?? null) ? $message['Attachments'] : []);
            $preview = devstack_render_mail_preview($message['HTML'], $parts,
                static fn(string $part): array|string => devstack_mailpit_request('attachment', ['id' => $id, 'part' => $part]),
                $externalImages);
        } catch (Throwable $e) {
            http_response_code(422);
            $preview = '<!doctype html><html><meta charset="utf-8"><p>Nie można wyświetlić HTML. Otwórz wiadomość w Mailpit.</p></html>';
        }
        header('Content-Type: text/html; charset=utf-8');
        header('X-Frame-Options: SAMEORIGIN');
        header('Content-Security-Policy: ' . devstack_mail_preview_policy($externalImages, devstack_panel_origin()));
        echo $preview;
        exit;
    }
    if ($method === 'GET' && preg_match('~^/api/mail/message/([A-Za-z0-9]{22})$~D', $path, $mailMatch)) {
        $respond(200, ['ok' => true, 'result' => devstack_mailpit_request('message', ['id' => $mailMatch[1]])]);
    }
    if ($method === 'GET' && preg_match('~^/api/mail/message/([A-Za-z0-9]{22})/part/([A-Za-z0-9][A-Za-z0-9._-]{0,63})$~D', $path, $mailMatch)) {
        $attachment = devstack_mailpit_request('attachment', ['id' => $mailMatch[1], 'part' => $mailMatch[2]]);
        header('Content-Type: application/octet-stream');
        header('Content-Disposition: attachment');
        header('Content-Length: ' . strlen($attachment));
        echo $attachment;
        exit;
    }
    if ($method === 'POST' && $path === '/api/mail/delete') {
        if (count($body) !== 1) throw new InvalidArgumentException('Wybierz jedną wiadomość do usunięcia.');
        $respond(200, ['ok' => true, 'result' => devstack_mailpit_request('delete', $body)]);
    }
    if ($method === 'POST' && $path === '/api/mail/delete-many') {
        $respond(200, ['ok' => true, 'result' => devstack_mailpit_request('delete-many', $body)]);
    }
    if ($method === 'POST' && $path === '/api/mail/clear') {
        $respond(200, ['ok' => true, 'result' => devstack_mailpit_request('clear', $body)]);
    }
    if ($method === 'POST' && $path === '/api/services/control') {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('service_control', $body)]);
    }
    if ($method === 'POST' && $path === '/api/services/autostart') {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('set_service_autostart', $body)]);
    }
    if ($method === 'POST' && $path === '/api/widget/services') {
        $respond(200, ['ok' => true, 'result' => devstack_rpc('set_widget_services', $body)]);
    }
    if ($method === 'POST' && $path === '/api/preferences') {
        $theme = $body['theme'] ?? null;
        if (!is_string($theme) || !in_array($theme, ['light', 'dark'], true) || count($body) !== 1) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowa wartość motywu.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('set_preferences', ['theme' => $theme])]);
    }
    $engineRoute = preg_match('~^/api/engines/([a-z][a-z0-9-]{1,39})$~D', $path, $engineMatch) === 1;
    if ($method === 'GET' && $engineRoute) {
        if (!devstack_engine_access_allowed()) {
            $respond(403, ['ok' => false, 'error' => 'Instalatory wymagają logowania lub jednorazowej zgody administratora na pracę bez hasła.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('engine_tool_status', ['engine' => $engineMatch[1]])]);
    }
    if ($method === 'POST' && $engineRoute) {
        if (!devstack_engine_access_allowed()) {
            $respond(403, ['ok' => false, 'error' => 'Instalatory wymagają logowania lub jednorazowej zgody administratora na pracę bez hasła.']);
        }
        if (count($body) !== 1 || !is_string($body['action'] ?? null) ||
            !in_array($body['action'], ['check', 'install-tool', 'update-tool'], true)) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowa operacja instalatora.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('engine_tool_action', [
            'engine' => $engineMatch[1], 'action' => $body['action'],
        ])]);
    }
    if ($method === 'GET' && preg_match('~^/api/projects/local-git/([a-z][a-z0-9-]{1,39})$~D', $path, $match)) {
        if (!devstack_ai_admin()) $respond(403, ['ok' => false, 'error' => 'Zaloguj się hasłem administratora.']);
        $respond(200, ['ok' => true, 'result' => devstack_rpc('local_git_status', ['slug' => $match[1]])]);
    }
    if ($method === 'POST' && $path === '/api/projects/local-git') {
        if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
            $respond(403, ['ok' => false, 'error' => 'Konfiguracja Git wymaga logowania hasłem z panelu DevStack.']);
        }
        if (count($body) !== 2 || !is_string($body['slug'] ?? null) || !is_string($body['revision'] ?? null)) {
            throw new InvalidArgumentException('Odśwież stan projektu.');
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('initialize_local_git', $body)]);
    }
    if ($method === 'POST' && $path === '/api/projects') {
        $engine = $body['engine'] ?? 'none';
        if (!is_string($engine) || !preg_match('~^[a-z][a-z0-9-]{1,39}$~D', $engine)) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowy framework.']);
        }
        if ($engine !== 'none' && !devstack_engine_access_allowed()) {
            $respond(403, ['ok' => false, 'error' => 'Instalatory wymagają logowania lub jednorazowej zgody administratora na pracę bez hasła.']);
        }
        $transport = [];
        if (array_key_exists('local_git', $body)) {
            if (!is_bool($body['local_git'])) throw new InvalidArgumentException('Nieprawidłowy wybór Git.');
            if ($body['local_git']) {
                if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
                    $respond(403, ['ok' => false, 'error' => 'Konfiguracja Git wymaga logowania hasłem z panelu DevStack.']);
                }
                $transport['local_git'] = true;
            }
        }
        if (array_key_exists('github', $body)) {
            $choice = $body['github'];
            if (!isset($transport['local_git']) || !$choice instanceof stdClass ||
                count((array)$choice) !== 2 ||
                !devstack_github_valid_input('save', ['slug' => $body['slug'] ?? null] + (array)$choice) ||
                empty($choice->repositories)) {
                throw new InvalidArgumentException('Sprawdź wybór repozytoriów GitHub.');
            }
            $transport['github'] = $choice;
        }
        if (array_key_exists('paperclip', $body)) {
            if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
                $respond(403, ['ok' => false, 'error' => 'Udostępnianie wymaga logowania hasłem z panelu DevStack.']);
            }
            $transport['paperclip'] = $body['paperclip'];
        }
        $database = array_key_exists('database', $body) ? $body['database'] : false;
        if (!is_bool($database) && !in_array($database, ['none', 'sqlite', 'mariadb'], true)) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowy wybór bazy danych.']);
        }
        if (($database === 'mariadb' || $database === true) &&
            ($engine !== 'laravel' || ($body['https'] ?? true) !== true)) {
            $respond(422, ['ok' => false, 'error' => 'MariaDB wymaga Laravel z włączonym HTTPS i izolacją PHP.']);
        }
        // Old clients explicitly requested a socket. New clients only
        // select the database and let Core determine its transport.
        if (array_key_exists('database_transport', $body)) {
            if ($body['database_transport'] !== 'isolated-unix' || $engine !== 'laravel' ||
                $database !== true || ($body['https'] ?? false) !== true) {
                $respond(422, ['ok' => false, 'error' => 'Nieprawidłowa konfiguracja bazy danych.']);
            }
            $transport['database_transport'] = 'isolated-unix';
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('create', [
            ...$transport,
            'slug' => $body['slug'] ?? null,
            'name' => $body['name'] ?? null,
            'domain' => $body['domain'] ?? null,
            'webroot' => $body['webroot'] ?? null,
            'database' => $database,
            'https' => $body['https'] ?? true,
            'local_mail' => $body['local_mail'] ?? false,
            'engine' => $engine,
            'starter_kit' => $body['starter_kit'] ?? 'none',
            'installer_options' => is_array($body['installer_options'] ?? []) && empty($body['installer_options'])
                ? (object) [] : ($body['installer_options'] ?? (object) []),
        ])]);
    }
    if ($method === 'POST' && $path === '/api/projects/test-db') {
        if (count($body) !== 1 || !is_string($body['slug'] ?? null)) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowe dane testu MariaDB.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('test_project_database', ['slug' => $body['slug']])]);
    }
    if ($method === 'POST' && $path === '/api/projects/delete') {
        $deleteFiles = ($body['delete_files'] ?? false) === true;
        $withRevision = array_key_exists('deletion_revision', $body);
        if (array_diff(array_keys($body), ['slug', 'confirmation', 'delete_database', 'deletion_revision', 'delete_files', 'confirm_files']) ||
            !is_string($body['slug'] ?? null) ||
            !is_string($body['confirmation'] ?? null) ||
            !is_bool($body['delete_database'] ?? null) ||
            ($withRevision && (!is_string($body['deletion_revision']) || !preg_match('~^[0-9a-f]{64}$~D', $body['deletion_revision']))) ||
            (array_key_exists('delete_files', $body) && !is_bool($body['delete_files'])) ||
            ($deleteFiles && (!$withRevision || ($body['confirm_files'] ?? null) !== $body['slug'])) ||
            (!$deleteFiles && array_key_exists('confirm_files', $body))) {
            $respond(422, ['ok' => false, 'error' => 'Nieprawidłowe dane usuwania projektu.']);
        }
        if ($deleteFiles && (!devstack_ai_admin() || !devstack_is_panel_origin($origin))) {
            $respond(403, ['ok' => false, 'error' => 'Usunięcie plików wymaga logowania hasłem z panelu DevStack.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('delete_project', $body)]);
    }
    if ($method === 'POST' && $path === '/api/reveal') {
        $pw = $body['password'] ?? null;
        if (devstack_password_required() && (!is_string($pw) || strlen($pw) > 300 || !devstack_password_valid($pw))) {
            $respond(403, ['ok' => false, 'error' => 'Potwierdź hasło panelu.']);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('reveal', ['slug' => $body['slug'] ?? null])]);
    }
    if ($method === 'POST' && $path === '/api/config/full') {
        if (devstack_password_required() && !devstack_login_limit()) {
            $respond(429, ['ok' => false, 'error' => 'Zbyt wiele prób uwierzytelnienia.']);
        }
        $pw = $body['password'] ?? null;
        if (devstack_password_required()) {
            if (!is_string($pw) || strlen($pw) > 300 || !devstack_password_valid($pw)) {
                devstack_login_limit(failure: true);
                $respond(403, ['ok' => false, 'error' => 'Potwierdź hasło panelu, aby zapisać zaawansowaną konfigurację.']);
            }
            devstack_login_limit(reset: true);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('update_full_config', [
            'slug' => $body['slug'] ?? null,
            'full_config' => $body['full_config'] ?? null,
        ])]);
    }
    if ($method === 'POST' && $path === '/api/config') {
        if (array_key_exists('rules', $body)) {
            if (count($body) !== 2 || !array_key_exists('slug', $body)) {
                throw new InvalidArgumentException('Nieprawidłowe pola konfiguracji Nginx.');
            }
            $respond(200, ['ok' => true, 'result' => devstack_rpc('update_config', [
                'slug' => $body['slug'],
                'rules' => $body['rules'],
            ])]);
        }
        $respond(200, ['ok' => true, 'result' => devstack_rpc('update_config', [
            'slug' => $body['slug'] ?? null,
            'overrides' => $body['overrides'] ?? null,
            'extra_locations' => $body['extra_locations'] ?? '',
        ])]);
    }
} catch (InvalidArgumentException $e) {
    $respond(422, ['ok' => false, 'error' => $e->getMessage()]);
} catch (Throwable $e) {
    error_log('DevStack error: ' . $e->getMessage());
    $respond(422, ['ok' => false, 'error' => $e->getMessage()], true);
}
$respond(404, ['ok' => false, 'error' => 'Nieznana operacja API.']);
