<?php
declare(strict_types=1);

function devstack_paperclip_read(callable $respond): never
{
    if (!devstack_ai_admin()) {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem administratora.']);
    }
    session_write_close();
    try {
        $state = devstack_rpc('paperclip_admin_state', []);
    } catch (Throwable) {
        $respond(503, ['ok' => false, 'error' => 'Stan Paperclip jest niedostępny.']);
    }
    $respond(200, ['ok' => true, 'result' => $state]);
}

function devstack_paperclip_stop(array $body, ?string $origin, callable $respond): never
{
    if (!devstack_ai_admin() || $origin !== 'https://devstack.test') {
        $respond(403, ['ok' => false, 'error' => 'Wymagane logowanie hasłem i żądanie z panelu DevStack.']);
    }
    $project = $body['project_id'] ?? null;
    $session = $body['session_id'] ?? null;
    $run = $body['run_id'] ?? null;
    if (count($body) !== 3 || !is_string($project) || !is_string($session) || !is_string($run) ||
        !preg_match('/\A[0-9a-f]{32}\z/', $project) || !preg_match('/\A[0-9a-f]{32}\z/', $session) ||
        !preg_match('/\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\z/', $run) ||
        $run === '00000000-0000-0000-0000-000000000000') {
        $respond(422, ['ok' => false, 'error' => 'Wymagany dokładny identyfikator projektu, sesji i uruchomienia.']);
    }
    session_write_close();
    $target = ['project_id' => $project, 'session_id' => $session, 'run_id' => $run];
    $unconfirmed = $target + ['settlement' => 'unconfirmed', 'outcome' => null];
    try {
        $result = devstack_rpc('paperclip_admin_stop', $target);
    } catch (Throwable) {
        $result = [];
    }
    if (($result['project_id'] ?? null) === $project && ($result['session_id'] ?? null) === $session &&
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
