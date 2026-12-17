<?php
declare(strict_types=1);

function devstack_paperclip_company_id(mixed $value): bool
{
    return is_string($value) && $value !== '00000000-0000-0000-0000-000000000000' &&
        preg_match('/\A[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\z/', $value);
}

function devstack_paperclip_organization_revision(mixed $value): bool
{
    return is_string($value) && preg_match('/\A[a-f0-9]{64}\z/', $value);
}

function devstack_paperclip_organization_result(array $reply, bool $writing): array
{
    $unknown = ['state' => 'unconfirmed'];
    $state = $reply['state'] ?? null;
    if (in_array($state, ['offline', 'denied', 'blocked', 'connect'], true)) {
        return ['state' => $state];
    }
    if ($writing) {
        return in_array($state, ['confirmed', 'stale', 'mapped', 'busy'], true) ? ['state' => $state] : $unknown;
    }
    $rows = $reply['companies'] ?? null;
    $localOnly = array_key_exists('localOnly', $reply) ? $reply['localOnly'] : false;
    if ($state !== 'ready' || !devstack_paperclip_organization_revision($reply['revision'] ?? null) ||
        !is_bool($localOnly) || !is_array($rows) || !array_is_list($rows) || count($rows) > 1000) {
        return $unknown;
    }
    // Keep the catalogue and its revision together. A partial list could hide
    // an existing binding, so reject the entire read on a malformed entry.
    $companies = [];
    $prefixes = [];
    foreach ($rows as $row) {
        if (!is_array($row) || !devstack_paperclip_company_id($row['id'] ?? null) || isset($companies[$row['id']]) ||
            !is_string($row['name'] ?? null) || trim($row['name']) === '' ||
            !preg_match('/\A[^\x00-\x1f\x7f]{1,255}\z/u', $row['name']) ||
            !is_string($row['prefix'] ?? null) || !preg_match('/\A[a-zA-Z0-9_-]{1,48}\z/', $row['prefix']) ||
            !devstack_paperclip_organization_revision($row['revision'] ?? null) ||
            !in_array($row['source'] ?? null, ['none', 'manual', 'project', 'default'], true) ||
            !is_bool($row['active'] ?? null) || ($localOnly && $row['active']) || !is_bool($row['mapped'] ?? null) ||
            ($row['source'] === 'none' && $row['mapped']) || ($row['source'] === 'project' && !$row['mapped']) ||
            isset($prefixes[strtoupper($row['prefix'])])) {
            return $unknown;
        }
        $prefixes[strtoupper($row['prefix'])] = true;
        $companies[$row['id']] = [
            'id' => $row['id'], 'name' => $row['name'], 'prefix' => $row['prefix'], 'revision' => $row['revision'],
            'source' => $row['source'], 'active' => $row['active'], 'mapped' => $row['mapped'],
        ];
    }
    $result = ['state' => 'ready', 'revision' => $reply['revision'], 'companies' => array_values($companies)];
    if ($localOnly) $result['localOnly'] = true;
    return $result;
}

// Only GET passes null. An empty POST must never become a catalogue request.
function devstack_paperclip_organizations(?array $change, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || (($change !== null || $origin !== null) && !devstack_is_panel_origin($origin))) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    if ($_GET || ($_SERVER['QUERY_STRING'] ?? '') !== '' ||
        ($change === null && ((int)($_SERVER['CONTENT_LENGTH'] ?? 0) !== 0 || !empty($_SERVER['HTTP_TRANSFER_ENCODING'])))) {
        $respond(422, ['ok' => false, 'error' => 'Pobierz pełną listę organizacji bez parametrów.']);
    }
    if ($change !== null && (count($change) !== 4 || !in_array($change['action'] ?? null, ['attach', 'detach'], true) ||
        !devstack_paperclip_company_id($change['company'] ?? null) ||
        !devstack_paperclip_organization_revision($change['company_revision'] ?? null) ||
        !devstack_paperclip_organization_revision($change['revision'] ?? null))) {
        $respond(422, ['ok' => false, 'error' => 'Wybierz organizację i działanie z aktualnej listy.']);
    }
    session_write_close();
    try {
        $reply = devstack_rpc('paperclip_admin_organizations', $change ?? []);
    } catch (Throwable) {
        // A write may have succeeded. Refresh the catalogue before retrying.
        $reply = [];
    }
    $respond(200, ['ok' => true, 'result' => devstack_paperclip_organization_result($reply, $change !== null)]);
}

function devstack_paperclip_agent_setup_result(string $action, array $result): array
{
    $state = $result['state'] ?? null;
    $unknown = ['state' => 'unconfirmed'];
    $label = static fn(mixed $v): bool => is_string($v) && trim($v) !== '' &&
        preg_match('/\A[^\x00-\x1f\x7f]{1,255}\z/u', $v);
    $role = static fn(mixed $v): bool => is_string($v) && preg_match('/\A[a-z_]{1,48}\z/', $v);
    if ($action === 'list' && $state === 'drafts') {
        $rows = $result['drafts'] ?? null;
        if (!is_array($rows) || !array_is_list($rows) || count($rows) > 1000) return $unknown;
        $out = [];
        foreach ($rows as $item) {
            if (!devstack_paperclip_company_id($item['id'] ?? null) || isset($out[$item['id']]) ||
                !$label($item['name'] ?? null) || !$role($item['role'] ?? null)) return $unknown;
            $out[$item['id']] = ['id' => $item['id'], 'name' => $item['name'], 'role' => $item['role']];
        }
        return ['state' => $state, 'drafts' => array_values($out)];
    }
    if ($action === 'preview' && $state === 'preview') {
        $choices = $result['choices'] ?? null;
        if (!$label($result['name'] ?? null) || !$role($result['role'] ?? null) ||
            !is_string($result['model'] ?? null) || !preg_match('/\A[A-Za-z0-9._-]{1,240}\z/', $result['model']) ||
            !is_bool($result['approval'] ?? null) || !is_bool($result['bound'] ?? null) ||
            !is_array($choices) || !array_is_list($choices) || !$choices || count($choices) > 1000 ||
            ($result['bound'] && count($choices) !== 1)) return $unknown;
        $out = [];
        foreach ($choices as $item) {
            if (!$label($item['label'] ?? null) || !in_array($item['mode'] ?? null, ['shared', 'delegated', 'responsible_user'], true) ||
                ($item['mode'] === 'responsible_user' && !$result['bound']) ||
                !devstack_paperclip_organization_revision($item['target'] ?? null) || isset($out[$item['target']]) ||
                !devstack_paperclip_organization_revision($item['revision'] ?? null)) return $unknown;
            $out[$item['target']] = ['label' => $item['label'], 'mode' => $item['mode'],
                'target' => $item['target'], 'revision' => $item['revision']];
        }
        return ['state' => $state, 'name' => $result['name'], 'role' => $result['role'], 'model' => $result['model'],
            'approval' => $result['approval'], 'bound' => $result['bound'], 'choices' => array_values($out)];
    }
    $states = ['conflict', 'unsupported', 'connection', 'blocked', 'denied', 'offline', 'stale', 'busy'];
    if ($action === 'finish' || $action === 'status') {
        $states = [...$states, 'ready', 'preparing', 'verifying', 'approval', 'approval_missing', 'failed', 'paused', 'draft'];
    }
    return in_array($state, $states, true) ? ['state' => $state] : $unknown;
}

function devstack_paperclip_agent_setup(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $action = $body['action'] ?? null;
    $fields = match ($action) { 'list' => 2, 'preview' => 3, 'status' => 4, 'finish' => 5, default => null };
    $extra = $action === 'finish' && array_key_exists('instructions', $body);
    if (!$fields || count($body) !== $fields + (int)$extra ||
        ($extra && (!is_string($body['instructions']) || mb_strlen($body['instructions']) > 3000)) ||
        !devstack_paperclip_company_id($body['company'] ?? null) ||
        ($fields >= 3 && !devstack_paperclip_company_id($body['agent'] ?? null)) ||
        ($fields >= 4 && !devstack_paperclip_organization_revision($body['target'] ?? null)) ||
        ($fields === 5 && !devstack_paperclip_organization_revision($body['revision'] ?? null))) {
        $respond(422, ['ok' => false, 'error' => 'Sprawdź organizację i wybierz aktualny szkic w Paperclip.']);
    }
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_agent_setup', $body);
    } catch (Throwable) {
        $result = [];
    }
    $respond(200, ['ok' => true, 'result' => devstack_paperclip_agent_setup_result($action, $result)]);
}

function devstack_paperclip_add_qwen(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    if (count($body) !== 2 || !is_string($body['company'] ?? null) ||
        !preg_match('/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/D', $body['company']) ||
        !is_string($body['company_revision'] ?? null) ||
        !preg_match('/^[a-f0-9]{64}$/D', $body['company_revision'])) {
        $respond(422, ['ok' => false, 'error' => 'Wybierz organizację z aktualnej listy.']);
    }
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_add_qwen', $body);
        $state = $result['state'] ?? null;
    } catch (Throwable) {
        // A lost response can follow a completed hire. Never resubmit here.
        $state = null;
    }
    $known = ['added', 'approval', 'existing', 'offline', 'stale', 'unsupported', 'conflict'];
    $respond(200, ['ok' => true, 'result' => [
        'state' => in_array($state, $known, true) ? $state : 'unconfirmed',
    ]]);
}

/**
 * Authenticated local owner recovery. Secrets never go into the notification
 * pipeline, URL, subprocess arguments, errors, or a persisted reset token.
 */
function devstack_paperclip_recover_owner(#[\SensitiveParameter] array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $password = $body['devstack_password'] ?? null;
    $newPassword = $body['new_password'] ?? null;
    $emailInput = $body['email'] ?? null;
    if (count($body) !== 3 || !is_string($emailInput) || strlen($emailInput) > 254 ||
        !is_string($newPassword) || strlen($newPassword) > 512 ||
        !preg_match('/\A[^\x00-\x1f\x7f]{1,128}\z/u', $newPassword)) {
        $respond(422, ['ok' => false, 'error' => 'Podaj poprawny adres i nowe hasło Paperclip (8–128 znaków).']);
    }
    // Match Better Auth's ECMAScript length bound (UTF-16 code units).
    $passwordUnits = preg_match_all('/./us', $newPassword) +
        preg_match_all('/[\x{10000}-\x{10ffff}]/u', $newPassword);
    if ($passwordUnits < 8 || $passwordUnits > 128) {
        $respond(422, ['ok' => false, 'error' => 'Podaj poprawny adres i nowe hasło Paperclip (8–128 znaków).']);
    }
    $email = strtolower(trim($emailInput));
    if (filter_var($email, FILTER_VALIDATE_EMAIL) === false ||
        !preg_match('/\A[a-z0-9_+%-]+(?:\.[a-z0-9_+%-]+)*@[a-z0-9.-]+\z/', $email)) {
        $respond(422, ['ok' => false, 'error' => 'Podaj poprawny adres i nowe hasło Paperclip (8–128 znaków).']);
    }
    // Reserve an attempt with the existing login throttle before checking the
    // real password. Mere activity in the current session is not fresh proof.
    if (!devstack_login_limit(reserve: true)) {
        $respond(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
    }
    if (!is_string($password) || strlen($password) > 300 || !devstack_password_valid($password)) {
        $respond(401, ['ok' => false, 'error' => 'Nieprawidłowe hasło DevStack.']);
    }
    if (!devstack_ai_admin()) {
        $respond(403, ['ok' => false, 'error' => 'Uwierzytelnienie DevStack uległo zmianie. Zaloguj się ponownie.']);
    }
    devstack_login_limit(reset: true);
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_recover_owner', [
            'devstack_password' => $password, 'email' => $email, 'new_password' => $newPassword,
        ]);
    } catch (Throwable) {
        $result = [];
    }
    if ($result === ['state' => 'confirmed']) {
        $respond(200, ['ok' => true, 'result' => ['state' => 'confirmed']]);
    }
    if ($result === ['state' => 'fresh-auth-required']) {
        $respond(401, ['ok' => false, 'error' => 'Nie można potwierdzić aktualnego hasła DevStack.']);
    }
    if ($result === ['state' => 'throttled']) {
        $respond(429, ['ok' => false, 'error' => 'Zbyt wiele prób. Spróbuj za 15 minut.']);
    }
    $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono odzyskania konta Paperclip.']);
}


function devstack_paperclip_read(callable $respond): never
{
    if (!devstack_ai_admin()) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem administratora.']);
    }
    session_write_close();
    try {
        $history = ($_GET['view'] ?? null) === 'history';
        $state = devstack_rpc('paperclip_admin_state', $history ? ['view' => 'history'] : []);
    } catch (Throwable) {
        $respond(503, ['ok' => false, 'error' => 'Stan Paperclip jest niedostępny.']);
    }
    $respond(200, ['ok' => true, 'result' => $state]);
}

function devstack_paperclip_stop(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $project = $body['project_id'] ?? null;
    $session = $body['session_id'] ?? null;
    $run = $body['run_id'] ?? null;
    if (count($body) !== 3 || !array_key_exists('project_id', $body) || !is_string($session) || !is_string($run) ||
        ($project !== null && (!is_string($project) || !preg_match('/\A[0-9a-f]{32}\z/', $project))) ||
        !preg_match('/\A[0-9a-f]{32}\z/', $session) ||
        !preg_match('/\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\z/', $run) ||
        $run === '00000000-0000-0000-0000-000000000000') {
        $respond(422, ['ok' => false, 'error' => 'Wymagany dokładny identyfikator projektu, sesji i uruchomienia.']);
    }
    session_write_close();
    $target = ['project_id' => $project, 'session_id' => $session, 'run_id' => $run];
    $unconfirmed = $target + ['settlement' => 'unconfirmed', 'outcome' => null];
    try {
        // The native owner may still be draining after the controller fenced
        // this run. Wait outside devstackd's accept loop, without replaying Stop.
        $deadline = hrtime(true) + 24_000_000_000;
        $result = devstack_rpc('paperclip_admin_stop', $target, $deadline);
        while ($result === $unconfirmed + ['reason' => 'pending'] && hrtime(true) + 500_000_000 < $deadline) {
            usleep(500_000);
            $result = devstack_rpc('paperclip_admin_state', ['view' => 'settlement'] + $target, $deadline);
        }
    } catch (Throwable) {
        $result = [];
    }
    if (is_array($result) && array_key_exists('project_id', $result) && $result['project_id'] === $project &&
        ($result['session_id'] ?? null) === $session &&
        ($result['run_id'] ?? null) === $run) {
        $outcome = $result['outcome'] ?? null;
        if (($result['settlement'] ?? null) === 'confirmed' &&
            in_array($outcome, ['passed', 'stopped', 'revoked', 'timed-out', 'probe-failed'], true)) {
            $respond(200, ['ok' => true, 'result' => $target + ['settlement' => 'confirmed', 'outcome' => $outcome]]);
        }
        if (($result['settlement'] ?? null) === 'unconfirmed' && ($result['reason'] ?? null) === 'stale') {
            $respond(409, ['ok' => false, 'error' => 'To uruchomienie nie jest już dostępne.',
                           'result' => $unconfirmed + ['reason' => 'stale']]);
        }
    }
    $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono zakończenia uruchomienia Paperclip.',
                   'result' => $unconfirmed + ['reason' => 'unavailable']], true);
}

function devstack_paperclip_access(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $project = $body['project_id'] ?? null;
    $profile = $body['profile'] ?? null;
    $revision = $body['previous_revision'] ?? null;
    $explicit = array_key_exists('services', $body);
    $services = $body['services'] ?? null;
    $activation = array_key_exists('activation_revision', $body);
    $activationRevision = $body['activation_revision'] ?? null;
    if (count($body) !== (($explicit || $activation) ? 4 : 3) || !is_string($project) || !is_string($revision) ||
        !preg_match('/\A[0-9a-f]{32}\z/', $project) || !preg_match('/\A[0-9a-f]{32}\z/', $revision) ||
        !in_array($profile, ['none', 'read-only', 'developer'], true) ||
        ($activation && ($explicit || $profile === 'none' || !is_string($activationRevision) ||
                         !preg_match('/\A[0-9a-f]{32}\z/', $activationRevision))) ||
        ($explicit && ($profile !== 'developer' || !is_array($services) ||
            $services !== array_values(array_filter(['dependencies', 'browser', 'private_mail', 'mariadb'],
                static fn($service) => in_array($service, $services, true)))))) {
        $respond(422, ['ok' => false, 'error' => 'Wymagany projekt, profil i poprzednia rewizja limitu.']);
    }
    session_write_close();
    $target = ['project_id' => $project, 'profile' => $profile, 'previous_revision' => $revision];
    if ($explicit) $target['services'] = $services;
    if ($activation) $target['activation_revision'] = $activationRevision;
    try {
        $result = devstack_rpc('paperclip_admin_access', $target);
    } catch (Throwable) {
        $result = [];
    }
    if (($result['project_id'] ?? null) === $project) {
        $cap = $result['cap'] ?? null;
        $next = is_array($cap) ? ($cap['revision'] ?? null) : null;
        $drain = $result['drain'] ?? null;
        if (($result['state'] ?? null) === 'confirmed' && ($cap['profile'] ?? null) === $profile &&
            is_string($next) && preg_match('/\A[0-9a-f]{32}\z/', $next) &&
            (!$explicit || ($cap['services'] ?? null) === $services) &&
            (!$activation || (($result['grant'] ?? null) === 'authorized' && $next === $revision && $drain === 'not_required')) &&
            in_array($drain, ['confirmed', 'not_required'], true)) {
            $confirmedCap = ['profile' => $profile, 'revision' => $next];
            if ($explicit) $confirmedCap['services'] = $services;
            $respond(200, ['ok' => true, 'result' => [
                'state' => 'confirmed', 'project_id' => $project,
                'cap' => $confirmedCap, 'drain' => $drain,
            ] + ($activation ? ['grant' => 'authorized'] : [])]);
        }
        if (($result['state'] ?? null) === 'stale') {
            $respond(409, ['ok' => false, 'error' => $activation ? 'Warunki aktywacji zmieniły się. Odśwież stan.' :
                                                                  'Limit projektu zmienił się. Odśwież stan.',
                           'result' => ['state' => 'stale', 'project_id' => $project]]);
        }
    }
    $respond(503, ['ok' => false, 'error' => $activation ? 'Nie potwierdzono aktywacji przydziału Paperclip.' :
                                                        'Nie potwierdzono zmiany limitu dostępu Paperclip.',
                   'result' => ['state' => 'unconfirmed', 'project_id' => $project]], true);
}


function devstack_paperclip_maintenance(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $action = $body['action'] ?? null;
    $revision = $body['previous_revision'] ?? null;
    if (count($body) !== 2 || !in_array($action, ['enable', 'disable'], true) ||
        !is_string($revision) || !preg_match('/\A[0-9a-f]{32}\z/', $revision)) {
        $respond(422, ['ok' => false, 'error' => 'Wymagana akcja i poprzednia rewizja blokady Paperclip.']);
    }
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_maintenance', ['action' => $action, 'previous_revision' => $revision]);
    } catch (Throwable) {
        $result = [];
    }
    $mode = $action === 'enable' ? 'open' : 'off';
    $next = $result['revision'] ?? null;
    if (($result['state'] ?? null) === 'confirmed' && ($result['mode'] ?? null) === $mode &&
        is_string($next) && preg_match('/\A[0-9a-f]{32}\z/', $next) && ($action !== 'enable' || $next !== $revision)) {
        $respond(200, ['ok' => true, 'result' => ['state' => 'confirmed', 'mode' => $mode, 'revision' => $next]]);
    }
    if (($result['state'] ?? null) === 'stale') {
        $respond(409, ['ok' => false, 'error' => 'Stan blokady Paperclip zmienił się. Odśwież panel.',
                       'result' => ['state' => 'stale']]);
    }
    $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono zmiany blokady Paperclip.',
                   'result' => ['state' => 'unconfirmed']], true);
}



function devstack_paperclip_mapping(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $project = $body['project_id'] ?? null;
    $remote = $body['paperclip_project_id'] ?? null;
    $revision = $body['previous_revision'] ?? null;
    $explicit = array_key_exists('paperclip_company_id', $body);
    $company = $body['paperclip_company_id'] ?? null;
    $uuid = static fn($value): bool => is_string($value) && $value !== '00000000-0000-0000-0000-000000000000'
        && preg_match('/\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/', $value) === 1;
    if (count($body) !== ($explicit ? 4 : 3) || !array_key_exists('paperclip_project_id', $body) ||
        !is_string($project) || !preg_match('/\A[0-9a-f]{32}\z/', $project) ||
        !is_string($revision) || !preg_match('/\A[0-9a-f]{64}\z/', $revision) ||
        ($remote !== null && !$uuid($remote)) || ($explicit && ($remote === null || !$uuid($company)))) {
        $respond(422, ['ok' => false, 'error' => 'Sprawdź projekt DevStack, UUID projektu i organizacji Paperclip oraz aktualną rewizję.']);
    }
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_mapping', $body);
    } catch (Throwable) {
        $result = [];
    }
    if (($result['state'] ?? null) === 'confirmed' && ($result['project_id'] ?? null) === $project &&
        array_key_exists('paperclip_project_id', $result) && $result['paperclip_project_id'] === $remote &&
        array_key_exists('paperclip_company_id', $result) === $explicit &&
        (!$explicit || $result['paperclip_company_id'] === $company)) {
        $respond(200, ['ok' => true, 'result' => [
            'state' => 'confirmed', 'project_id' => $project, 'paperclip_project_id' => $remote,
            ...($explicit ? ['paperclip_company_id' => $company] : []),
        ]]);
    }
    $error = match ($result['state'] ?? null) {
        'stale' => 'Powiązanie lub blokada zmieniły się. Odśwież panel.',
        'blocked' => 'Zmiana powiązania jest zablokowana. Odśwież panel i sprawdź stan lokalnej blokady oraz dostęp do wybranego projektu.',
        'duplicate' => 'Ten UUID Paperclip jest już powiązany z innym projektem DevStack.',
        default => null,
    };
    if ($error !== null) {
        $respond(409, ['ok' => false, 'error' => $error]);
    }
    $respond(503, ['ok' => false, 'error' => 'Nie potwierdzono zmiany powiązania projektu Paperclip.'], true);
}

function devstack_paperclip_panel(#[SensitiveParameter] array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || !devstack_is_panel_origin($origin)) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem w panelu DevStack.']);
    }
    $action = $body['action'] ?? null;
    $org = 'company companyRevision';
    $person = 'agent name role title manager budget';
    $fields = match ($action) {
        'overview' => '', 'scope' => 'company', 'models' => 'company adapter', 'company-create' => 'name description',
        'agent-draft' => "$org $person adapter connection model",
        'company-edit' => "$org name description", 'archive', 'qwen' => $org, 'llama' => "$org launcher name",
        'key-create' => "$org slug name scope allAgents apiKey",
        'connection-edit' => "$org connection name", 'connection-remove' => "$org connection",
        'agent-create' => "$org $person connection model effort instructions",
        'agent-edit' => "$org $person revision",
        'runtime' => "$org agent revision connection model",
        'pause', 'resume', 'retry', 'approve', 'agent-delete' => "$org agent revision",
        default => null,
    };
    $valid = $fields !== null && !$_GET && ($_SERVER['QUERY_STRING'] ?? '') === '';
    $expected = $fields ? explode(' ', $fields) : [];
    foreach ($expected as $field) {
        $value = $body[$field] ?? null;
        $valid = $valid && array_key_exists($field, $body) && match ($field) {
            'company', 'agent' => devstack_paperclip_company_id($value),
            'manager' => $value === null || devstack_paperclip_company_id($value),
            'connection' => (in_array($action, ['runtime', 'agent-draft'], true) && $value === null) || devstack_paperclip_organization_revision($value),
            'revision', 'companyRevision', 'launcher' => devstack_paperclip_organization_revision($value),
            'budget' => is_int($value) && $value >= 0 && $value <= 2147483647,
            'allAgents' => is_bool($value),
            'apiKey' => is_string($value) && preg_match('/\A[!-~]{1,8192}\z/', $value),
            default => is_string($value),
        };
    }
    if (!$valid || count($body) !== count($expected) + 1) {
        $respond(422, ['ok' => false, 'error' => 'Sprawdź dane formularza Paperclip.']);
    }
    session_write_close();
    try {
        $result = devstack_rpc('paperclip_admin_panel', $body);
    } catch (Throwable) {
        $result = [];
    }
    // Read projections come from the trusted helper. No mutation can return
    // request data, a Board response, an exception or an arbitrary message.
    $state = $result['state'] ?? null;
    if ($action === 'models' && $state === 'models' && ($result['company'] ?? null) === $body['company']
        && ($result['adapter'] ?? null) === $body['adapter'] && is_array($result['models'] ?? null)
        && array_is_list($result['models']) && count(array_filter($result['models'], 'is_string')) === count($result['models'])) {
        $respond(200, ['ok' => true, 'result' => ['state'=>'models', 'adapter'=>$body['adapter'],
                 'company'=>$body['company'], 'models'=>$result['models']]]);
    }
    if ($action === 'overview' && $state === 'overview') {
        $keys = ['state', 'version', 'groups', 'companies', 'authorization'];
        $respond(200, ['ok' => true, 'result' => array_intersect_key($result, array_flip($keys))]);
    }
    if ($action === 'scope' && $state === 'scope' && ($result['company'] ?? null) === $body['company']) {
        $keys = ['state', 'company', 'roles', 'connections', 'providers', 'agents', 'native', 'models', 'adapters',
                 'draftAdapters', 'runnerDrafts', 'efforts', 'issues', 'runs', 'localModels'];
        $respond(200, ['ok' => true, 'result' => array_intersect_key($result, array_flip($keys))]);
    }
    $states = ['invalid', 'offline', 'connect', 'denied', 'incompatible', 'unsupported', 'blocked',
               'mapped', 'busy', 'stale', 'connection', 'ambiguous', 'conflict', 'unconfirmed'];
    if (!in_array($action, ['overview', 'scope', 'models'], true)) {
        if ($action === 'agent-draft') $states[] = 'saved';
        $states = [...$states, 'confirmed', 'added', 'existing', 'ready', 'approval', 'approval_missing',
                   'paused', 'pausing', 'resuming', 'failed', 'preparing', 'verifying', 'draft'];
    }
    $reply = ['state' => in_array($state, $states, true) ? $state : 'unconfirmed'];
    if ($action === 'company-create' && $state === 'confirmed' && devstack_paperclip_company_id($result['company'] ?? null)) {
        $reply['company'] = $result['company'];
    }
    $respond(200, ['ok' => true, 'result' => $reply]);
}
