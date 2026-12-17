<?php
declare(strict_types=1);

/** Browser identity of the selected trusted vhost; never use forwarded hosts. */
function devstack_panel_origin(): ?string
{
    $host = strtolower((string)($_SERVER['HTTP_HOST'] ?? ''));
    return $host === 'devstack.local' && ($_SERVER['SERVER_NAME'] ?? '') === 'devstack.local'
        ? 'https://devstack.local' : null;
}

function devstack_is_panel_origin(?string $origin): bool
{
    return $origin !== null && $origin === devstack_panel_origin();
}

/** Local-only session boundary for the DevStack web process. */
function devstack_boot(bool $session = true): void
{
    $panelOrigin = devstack_panel_origin();
    if ($panelOrigin === null) {
        http_response_code(421);
        exit('Unknown host');
    }
    if (($_SERVER['HTTPS'] ?? '') !== 'on') {
        http_response_code(403);
        exit('HTTPS required');
    }
    header('Cache-Control: no-store, private');
    header('Pragma: no-cache');
    header('X-Content-Type-Options: nosniff');
    header('Referrer-Policy: no-referrer');
    header('X-Frame-Options: DENY');
    header('Permissions-Policy: camera=(), microphone=(), geolocation=()');
    header("Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; frame-src {$panelOrigin}/api/mail/message/; form-action 'self' https://github.com/settings/apps/new; base-uri 'none'; frame-ancestors 'none'");
    if (!$session) return;
    ini_set('session.use_strict_mode', '1');
    ini_set('session.use_only_cookies', '1');
    ini_set('session.gc_maxlifetime', '28800');
    session_name('DEVSTACKSESSID');
    session_set_cookie_params([
        'lifetime' => 0, 'path' => '/', 'secure' => true,
        'httponly' => true, 'samesite' => 'Strict',
    ]);
    session_start();
    if (!isset($_SESSION['csrf']) || !is_string($_SESSION['csrf'])) {
        $_SESSION['csrf'] = bin2hex(random_bytes(32));
    }
}

/**
 * Explicit opt-in for passwordless localhost operation.
 * Missing/unreadable/invalid mode files require authentication (fail closed).
 */
function devstack_password_required(?string $modeFile = null): bool
{
    $mode = @file_get_contents($modeFile ?? '/etc/devstack/auth.mode');
    return !is_string($mode) || trim($mode) !== 'disabled';
}

/** The caller must still pass the normal session and CSRF checks.
 * Passwordless framework operations require separate administrator consent.
 * Missing, unreadable or invalid opt-in files never grant this permission.
 */
function devstack_engine_access_allowed(?string $modeFile = null, ?string $allowFile = null): bool
{
    if (devstack_password_required($modeFile)) return true;
    $mode = @file_get_contents($allowFile ?? '/etc/devstack/engine-access.mode');
    return is_string($mode) && trim($mode) === 'allow-passwordless';
}

function devstack_is_authenticated(?bool $passwordRequired = null): bool
{
    if (($passwordRequired ?? devstack_password_required()) === false) return true;
    return devstack_password_session_matches(devstack_login_binding());
}

function devstack_password_session_matches(?string $current): bool
{
    $bound = $_SESSION['password_login'] ?? null;
    return ($_SESSION['authenticated'] ?? false) === true &&
        time() - (int)($_SESSION['last_seen'] ?? 0) < 28800 &&
        $current !== null && is_string($bound) && hash_equals($current, $bound);
}

function devstack_password_valid(#[\SensitiveParameter] string $candidate): bool
{
    $hash = @file_get_contents('/etc/devstack/auth.hash');
    return is_string($hash) && password_verify($candidate, trim($hash));
}

function devstack_csrf_valid(mixed $token): bool
{
    return is_string($token) && isset($_SESSION['csrf']) && is_string($_SESSION['csrf']) &&
        hash_equals($_SESSION['csrf'], $token);
}

function devstack_login_binding(bool $explicit = false, string $dir = '/etc/devstack'): ?string
{
    $mode = @fopen($dir . '/auth.mode', 'rb');
    $policy = 'required-by-default';
    if ($mode !== false) {
        try {
            $info = fstat($mode);
            $raw = stream_get_contents($mode, 33);
            $value = is_string($raw) && strlen($raw) <= 32 ? trim($raw) : '';
            if ($value === 'disabled') return null;
            if ($value === 'required' && $info) $policy = $info['dev'] . '/' . $info['ino'] . '/' . $info['ctime'];
        } finally {
            fclose($mode);
        }
    }
    if ($explicit && $policy === 'required-by-default') return null;
    $hash = @file_get_contents($dir . '/auth.hash', false, null, 0, 1025);
    return is_string($hash) && trim($hash) !== '' && strlen($hash) <= 1024
        ? hash('sha256', $policy . '/' . $hash) : null;
}

function devstack_ai_login_binding(): ?string
{
    return devstack_login_binding(explicit: true);
}

function devstack_ai_admin(): bool
{
    return devstack_password_session_matches(devstack_ai_login_binding());
}

const DEVSTACK_GITHUB_CALLBACK = '/api/github/callback';
const DEVSTACK_GITHUB_COOKIE = '__Secure-DevStackGitHub';

function devstack_github_cookie(#[\SensitiveParameter] ?string $browser): void
{
    setcookie(DEVSTACK_GITHUB_COOKIE, $browser ?? '', [
        'expires' => $browser === null ? 1 : time() + 3500,
        'path' => DEVSTACK_GITHUB_CALLBACK, 'secure' => true, 'httponly' => true, 'samesite' => 'Lax',
    ]);
}

/** GitHub returns two opaque fields, in either order. The controller checks
 * the original challenge and consumes it before accepting a registration. */
function devstack_github_callback_payload(#[\SensitiveParameter] string $uri, #[\SensitiveParameter] mixed $browser): ?array
{
    if (!is_string($browser) || !preg_match('~^[0-9a-f]{64}$~D', $browser) ||
        !str_starts_with($uri, DEVSTACK_GITHUB_CALLBACK . '?')) return null;
    $query = substr($uri, strlen(DEVSTACK_GITHUB_CALLBACK) + 1);
    if (!preg_match('~^(?:code|state)=[a-zA-Z0-9_-]{8,256}&(?:code|state)=[a-zA-Z0-9_-]{8,256}$~D', $query)) return null;
    parse_str($query, $fields);
    if (!isset($fields['code'], $fields['state']) || !preg_match('~^[0-9a-f]{64}$~D', $fields['state'])) return null;
    return $fields + ['browser' => $browser];
}

function devstack_github_valid_input(string $action, array $data): bool
{
    if ($action === 'status' || $action === 'connect') return $data === [];
    $revision = $data['revision'] ?? null;
    if ($action === 'disconnect') {
        return count($data) === 1 && is_string($revision) && preg_match('~^[0-9a-f]{32}$~D', $revision);
    }
    if (!is_string($data['slug'] ?? null) || !preg_match('~^[a-z][a-z0-9-]{1,39}$~D', $data['slug'])) return false;
    if ($action === 'project') return count($data) === 1;
    if (!is_string($revision)) return false;
    if ($action === 'approval') {
        return count($data) === 4 && is_bool($data['allow'] ?? null) && is_string($data['id'] ?? null) &&
            preg_match('~^[0-9a-f]{64}$~D', $revision) && $data['id'] === 'op-' . substr($revision, 0, 32);
    }
    $repositories = $data['repositories'] ?? null;
    if ($action !== 'save' || count($data) !== 3 || !preg_match('~^[0-9a-f]{64}$~D', $revision) ||
        !is_array($repositories) || !array_is_list($repositories)) return false;
    $ids = [];
    foreach ($repositories as $row) {
        if (!$row instanceof stdClass || count((array)$row) !== 2 ||
            !is_int($row->id ?? null) || $row->id < 1 || $row->id > 9007199254740991 ||
            isset($ids[$row->id]) || !in_array($row->access ?? null, ['read', 'write', 'ask'], true)) return false;
        $ids[$row->id] = true;
    }
    return true;
}

function devstack_github(string $action, array $data, callable $respond): never
{
    if (!devstack_ai_admin() || (isset($_SERVER['HTTP_ORIGIN']) && !devstack_is_panel_origin($_SERVER['HTTP_ORIGIN']))) {
        $respond(403, ['ok' => false, 'error' => 'Zaloguj się hasłem administratora w panelu DevStack.']);
    }
    if (!devstack_github_valid_input($action, $data)) {
        $respond(422, ['ok' => false, 'error' => 'Sprawdź dane operacji GitHub.']);
    }
    if ($action === 'connect' && ($_SERVER['DEVSTACK_GITHUB_CALLBACK_PRIVATE'] ?? null) !== '1') {
        $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono konfiguracji powrotu z GitHub.']);
    }
    session_write_close();
    try {
        if ($action === 'connect') $data['browser'] = bin2hex(random_bytes(32));
        $result = devstack_rpc('github_service', ['action' => $action, 'payload' => (object)$data]);
    } catch (Throwable) {
        $result = [];
    }
    if (!is_string($result['state'] ?? null) || $result['state'] === 'error') {
        $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono operacji GitHub. Sprawdź bieżący stan i uprawnienia.'], true);
    }
    if ($action === 'connect') devstack_github_cookie($data['browser']);
    if ($action === 'disconnect') devstack_github_cookie(null);
    $respond(200, ['ok' => true, 'result' => $result]);
}

function devstack_project_database_owner(#[\SensitiveParameter] array $body, ?string $origin): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        devstack_json(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem administratora z panelu DevStack.']);
    }
    $action = $body['action'] ?? null;
    $slug = $body['slug'] ?? null;
    $revision = $body['revision'] ?? null;
    $password = $body['password'] ?? null;
    if (count($body) !== 4 || !in_array($action, ['enable', 'disable'], true) ||
        !is_string($slug) || !preg_match('~^[a-z][a-z0-9-]{1,39}$~D', $slug) ||
        !is_string($revision) || !preg_match('~^[0-9a-f]{64}$~D', $revision) ||
        !is_string($password) || $password === '' || strlen($password) > 300) {
        devstack_json(422, ['ok' => false, 'error' => 'Nieprawidłowe dane dostępu do bazy.']);
    }
    if (!devstack_login_limit(reserve: true)) {
        devstack_json(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
    }
    if (!devstack_password_valid($password) || !devstack_ai_admin()) {
        devstack_json(403, ['ok' => false, 'error' => 'Potwierdź aktualne hasło administratora DevStack.']);
    }
    devstack_login_limit(reset: true);
    session_write_close();
    $result = devstack_rpc('project_database_owner', compact('action', 'slug', 'revision'));
    if ($action === 'enable' && ($result['state'] ?? null) === 'enabled' &&
        is_string($result['user'] ?? null) && preg_match('~^own[a-z0-9]+$~D', $result['user']) &&
        is_string($result['password'] ?? null) && preg_match('~^[A-Za-z0-9_-]{48}$~D', $result['password'])) {
        devstack_json(200, ['ok' => true, 'result' => [
            'state' => 'enabled', 'user' => $result['user'], 'password' => $result['password'],
        ]]);
    }
    if ($action === 'disable' && $result === ['state' => 'disabled']) {
        devstack_json(200, ['ok' => true, 'result' => $result]);
    }
    if ($result === ['state' => 'stale'] || $result === ['state' => 'busy']) {
        devstack_json(409, ['ok' => false, 'error' => 'Projekt się zmienił lub trwa inna operacja. Odśwież panel.']);
    }
    devstack_json(503, ['ok' => false, 'error' => 'Nie potwierdzono zmiany dostępu do bazy.']);
}

function devstack_password_change_input(#[\SensitiveParameter] array $body): bool
{
    $current = $body['current_password'] ?? null;
    $next = $body['new_password'] ?? null;
    $confirm = $body['confirmation'] ?? null;
    return count($body) === 3 && is_string($current) && strlen($current) >= 1 && strlen($current) <= 300 &&
        is_string($next) && strlen($next) >= 8 && strlen($next) <= 200 &&
        !preg_match('/[\x00-\x1f\x7f]/', $next) && is_string($confirm) && $next === $confirm && $next !== $current;
}

function devstack_change_panel_password(#[\SensitiveParameter] array $body): never
{
    if (!devstack_ai_admin()) {
        devstack_json(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem administratora.']);
    }
    if (!devstack_password_change_input($body)) {
        devstack_json(422, ['ok' => false, 'error' => 'Nowe hasło musi być inne, zgodne z potwierdzeniem i mieć 8–200 bajtów.']);
    }
    if (!devstack_login_limit(reserve: true)) {
        devstack_json(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
    }
    $binding = $_SESSION['password_login'];
    session_write_close();
    try {
        $result = devstack_rpc('change_panel_password', $body + ['binding' => $binding]);
    } catch (Throwable) {
        $result = [];
    }
    if ($result === ['state' => 'confirmed']) {
        devstack_login_limit(reset: true);
        devstack_json(200, ['ok' => true, 'result' => ['state' => 'confirmed']]);
    }
    if ($result === ['state' => 'incorrect-current']) {
        devstack_json(401, ['ok' => false, 'error' => 'Nieprawidłowe aktualne hasło.']);
    }
    if ($result === ['state' => 'stale'] || $result === ['state' => 'busy']) {
        devstack_json(409, ['ok' => false, 'error' => 'Stan logowania się zmienił lub trwa inna zmiana hasła.']);
    }
    if ($result === ['state' => 'throttled']) {
        devstack_json(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
    }
    devstack_json(503, ['ok' => false, 'error' => 'Nie potwierdzono zmiany hasła.']);
}

/**
 * Encode RPC data as a JSON object even when the PHP array is empty.
 * Python devstackd validates that the "data" member is an object, not [].
 */
function devstack_rpc_wire(string $op, #[\SensitiveParameter] array $data): string
{
    return json_encode(['op' => $op, 'data' => (object) $data], JSON_THROW_ON_ERROR);
}

function devstack_rpc(string $op, #[\SensitiveParameter] array $data, ?int $deadline = null): array
{
    $connect = $deadline === null ? 3.0 : min(3.0, ($deadline - hrtime(true)) / 1e9);
    if ($connect <= 0) throw new RuntimeException('Upłynął czas oczekiwania na pomocnika.');
    $stream = @stream_socket_client('unix:///run/devstack/control.sock', $errno, $errstr, $connect);
    if ($stream === false) {
        throw new RuntimeException('Pomocnik systemowy DevStack jest niedostępny.');
    }
    try {
        return devstack_rpc_exchange($stream, $op, $data, $deadline);
    } finally {
        fclose($stream);
    }
}

function devstack_rpc_exchange($stream, string $op, #[\SensitiveParameter] array $data, ?int $deadline = null): array
{
    // Recovery allows 4 seconds for fresh proof, 45 for the receipt and
    // cleanup/reply time. With the 3-second connect, leave 4 for FastCGI.
    if ($deadline === null) {
        stream_set_timeout($stream, $op === 'paperclip_admin_recover_owner' ? 53 : 30);
    } else {
        $us = intdiv($deadline - hrtime(true), 1000);
        if ($us <= 0 || !stream_set_timeout($stream, intdiv($us, 1_000_000), $us % 1_000_000)) {
            throw new RuntimeException('Upłynął czas oczekiwania na pomocnika.');
        }
    }
    $wire = devstack_rpc_wire($op, $data);
    if (strlen($wire) > 65536) {
        throw new InvalidArgumentException('Żądanie jest zbyt długie.');
    }
    if (fwrite($stream, $wire . "\n") !== strlen($wire) + 1) {
        throw new RuntimeException('Błąd połączenia z pomocnikiem.');
    }
    $response = fgets($stream, 131072);
    if (($deadline !== null && hrtime(true) >= $deadline) || !is_string($response) || !str_ends_with($response, "\n")) {
        throw new RuntimeException('Niepełna odpowiedź pomocnika.');
    }
    $decoded = json_decode($response, true, 16, JSON_THROW_ON_ERROR);
    if (!is_array($decoded)) {
        throw new RuntimeException('Nieprawidłowa odpowiedź pomocnika.');
    }
    if (($decoded['ok'] ?? false) !== true) {
        throw new RuntimeException((string)($decoded['error'] ?? 'Operacja nie powiodła się.'));
    }
    return is_array($decoded['result'] ?? null) ? $decoded['result'] : [];
}

/**
 * Replace build-time HTML placeholders with the trusted server-side UI theme.
 * No inline script, cookie or client-side prepaint request is needed.
 */
function devstack_theme_html(string $html, string $theme): string
{
    foreach (['__DEVSTACK_THEME_CLASS__', '__DEVSTACK_SCHEME__', '__DEVSTACK_THEME_COLOR__'] as $marker) {
        if (!str_contains($html, $marker)) {
            throw new RuntimeException('Frontend HTML is missing a theme placeholder. Rebuild the frontend.');
        }
    }
    $dark = $theme === 'dark';
    return str_replace(
        ['__DEVSTACK_THEME_CLASS__', '__DEVSTACK_SCHEME__', '__DEVSTACK_THEME_COLOR__'],
        [$dark ? 'dark' : 'light', $dark ? 'dark' : 'light', $dark ? '#1c2028' : '#f8fafc'],
        $html,
    );
}

function devstack_json(int $status, array $value): never
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($value, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    exit;
}

function devstack_body(): array
{
    if ((int)($_SERVER['CONTENT_LENGTH'] ?? 0) > 16384) {
        devstack_json(413, ['ok' => false, 'error' => 'Żądanie jest zbyt duże.']);
    }
    $raw = file_get_contents('php://input', false, null, 0, 16385);
    if (!is_string($raw) || strlen($raw) > 16384) {
        devstack_json(413, ['ok' => false, 'error' => 'Żądanie jest zbyt duże.']);
    }
    try {
        $object = json_decode($raw, false, 16, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        devstack_json(400, ['ok' => false, 'error' => 'Nieprawidłowy JSON.']);
    }
    if (!is_object($object)) {
        devstack_json(400, ['ok' => false, 'error' => 'Oczekiwano obiektu JSON.']);
    }
    return (array)$object;
}

/** Rate limit independent of browser cookies; local panel, one workstation. */
function devstack_login_limit(bool $failure = false, bool $reset = false, bool $reserve = false, ?string $path = null): bool
{
    $file = $path ?? '/var/lib/devstack-web/sessions/login-attempts.json';
    $fp = @fopen($file, 'c+');
    if ($fp === false) {
        // Fail closed if throttling data is inaccessible.
        return false;
    }
    try {
        if (!flock($fp, LOCK_EX)) return false;
        $content = stream_get_contents($fp);
        $times = json_decode($content ?: '[]', true);
        if (!is_array($times)) $times = [];
        $times = array_values(array_filter($times, static fn($n) => is_int($n) && $n > time() - 900));
        $allowed = count($times) < 8;
        if ($reset) $times = [];
        elseif ($failure || ($reserve && $allowed)) $times[] = time();
        rewind($fp);
        ftruncate($fp, 0);
        fwrite($fp, json_encode($times, JSON_THROW_ON_ERROR));
        fflush($fp);
        return $allowed;
    } finally {
        flock($fp, LOCK_UN);
        fclose($fp);
    }
}

/** Fixed loopback Mailpit API; never accept a URL, arbitrary path or method. */
function devstack_mailpit_target(string $action, array $data): array
{
    if ($action === 'list') {
        $start = $data['start'] ?? '0';
        $query = $data['query'] ?? '';
        if (!is_string($start) || !preg_match('~^[0-9]{1,4}$~D', $start) ||
            (int)$start > 500 || !is_string($query) || strlen($query) > 200 ||
            preg_match('~[\x00-\x1f\x7f]~', $query)) {
            throw new InvalidArgumentException('Nieprawidłowe wyszukiwanie wiadomości.');
        }
        $query = trim($query);
        return ['GET', ($query === '' ? '/messages?' : '/search?query=' . rawurlencode($query) . '&') .
                'start=' . (int)$start . '&limit=40', null];
    }
    if ($action === 'clear') {
        if (count($data) !== 1 || ($data['confirmation'] ?? null) !== 'delete-all') {
            throw new InvalidArgumentException('Potwierdź opróżnienie całej skrzynki.');
        }
        return ['DELETE', '/messages', '{"IDs":[]}'];
    }
    if ($action === 'delete-many') {
        $ids = $data['ids'] ?? null;
        if (count($data) !== 1 || !is_array($ids) || !array_is_list($ids) || count($ids) < 1 || count($ids) > 40) {
            throw new InvalidArgumentException('Wybierz od 1 do 40 wiadomości.');
        }
        foreach ($ids as $id) {
            if (!is_string($id) || !preg_match('~^[A-Za-z0-9]{22}$~D', $id)) {
                throw new InvalidArgumentException('Nieprawidłowy identyfikator wiadomości.');
            }
        }
        return ['DELETE', '/messages', json_encode(['IDs' => array_values(array_unique($ids))], JSON_THROW_ON_ERROR)];
    }
    $id = $data['id'] ?? null;
    // Mailpit 1.34 uses 22-character shortuuid identifiers; exclude "latest".
    if (!is_string($id) || !preg_match('~^[A-Za-z0-9]{22}$~D', $id)) {
        throw new InvalidArgumentException('Nieprawidłowy identyfikator wiadomości.');
    }
    if ($action === 'message') return ['GET', '/message/' . $id, null];
    if ($action === 'delete') return ['DELETE', '/messages', json_encode(['IDs' => [$id]], JSON_THROW_ON_ERROR)];
    if ($action === 'attachment') {
        $part = $data['part'] ?? null;
        if (!is_string($part) || !preg_match('~^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$~D', $part)) {
            throw new InvalidArgumentException('Nieprawidłowy identyfikator załącznika.');
        }
        return ['GET', '/message/' . $id . '/part/' . rawurlencode($part), null];
    }
    throw new InvalidArgumentException('Nieznana operacja poczty.');
}

function devstack_mailpit_request(string $action, array $data): array|string
{
    [$method, $path, $body] = devstack_mailpit_target($action, $data);
    if (!is_file('/etc/systemd/system/devstack-mailpit.service')) {
        throw new RuntimeException('Zainstaluj lokalną skrzynkę Mailpit.');
    }
    $headers = "Accept-Encoding: identity\r\nConnection: close\r\n";
    $http = ['method' => $method, 'timeout' => 4.0, 'ignore_errors' => true,
             'follow_location' => 0, 'max_redirects' => 0];
    if ($body !== null) {
        $headers .= "Content-Type: application/json\r\n";
        $http['content'] = $body;
    }
    $http['header'] = $headers;
    $limit = $action === 'attachment' ? 10 * 1024 * 1024 : 4 * 1024 * 1024;
    $response = @file_get_contents('http://127.0.0.1:8025/api/v1' . $path, false,
                                  stream_context_create(['http' => $http]), 0, $limit + 1);
    $responseHeaders = function_exists('http_get_last_response_headers')
        ? http_get_last_response_headers() : ($http_response_header ?? []);
    if (!is_string($response) || !preg_match('~^HTTP/\S+ 2[0-9]{2}(?: |$)~', $responseHeaders[0] ?? '')) {
        throw new RuntimeException('Skrzynka Mailpit jest niedostępna lub wiadomość już nie istnieje.');
    }
    if (strlen($response) > $limit) {
        throw new RuntimeException('Wiadomość jest za duża dla podglądu DevStack. Użyj pełnego interfejsu Mailpit.');
    }
    if ($action === 'attachment') return $response;
    if (in_array($action, ['delete', 'delete-many', 'clear'], true)) {
        if (trim($response) !== 'ok') throw new RuntimeException('Mailpit nie potwierdził usunięcia.');
        return ['deleted' => true];
    }
    try {
        $decoded = json_decode($response, true, 32, JSON_THROW_ON_ERROR);
    } catch (JsonException $e) {
        throw new RuntimeException('Nieprawidłowa odpowiedź Mailpit.');
    }
    if (!is_array($decoded)) throw new RuntimeException('Nieprawidłowa odpowiedź Mailpit.');
    return $decoded;
}
