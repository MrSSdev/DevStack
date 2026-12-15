<?php
declare(strict_types=1);
require __DIR__ . '/../backend/paperclip-admin.php';

final class StopReply extends RuntimeException {
    public function __construct(public int $status, public array $payload) {}
}
function devstack_ai_admin(): bool { return true; }
function devstack_is_panel_origin(?string $origin): bool { return $origin === 'https://devstack.local'; }
function devstack_rpc(string $op, array $data, int $deadline): array {
    $GLOBALS['deadlines'][] = $deadline;
    $GLOBALS['calls'][] = [$op, $data];
    return array_shift($GLOBALS['results']);
}
function expect_stop(array $target, array $results, int $status): void {
    $GLOBALS['calls'] = [];
    $GLOBALS['deadlines'] = [];
    $GLOBALS['results'] = $results;
    try {
        devstack_paperclip_stop($target, 'https://devstack.local', static function(int $code, array $payload): never {
            throw new StopReply($code, $payload);
        });
    } catch (StopReply $reply) {
        $expected = [['paperclip_admin_stop', $target]];
        foreach (array_slice($results, 1) as $_) {
            $expected[] = ['paperclip_admin_state', ['view' => 'settlement'] + $target];
        }
        if (count(array_unique($GLOBALS['deadlines'])) !== 1 ||
            $GLOBALS['calls'] !== $expected || $reply->status !== $status ||
            ($reply->payload['ok'] ?? null) !== ($status === 200) ||
            ($status === 200 && $reply->payload['result'] !== end($results))) {
            throw new RuntimeException('Unexpected Stop request, receipt or status');
        }
    }
}

$target = ['project_id' => str_repeat('a', 32), 'session_id' => str_repeat('b', 32),
           'run_id' => 'a8106704-279d-454c-a24c-fb0100b87963'];
$pending = $target + ['settlement' => 'unconfirmed', 'outcome' => null, 'reason' => 'pending'];
$confirmed = $target + ['settlement' => 'confirmed', 'outcome' => 'stopped'];
expect_stop($target, [$pending, $pending, $confirmed], 200);
expect_stop($target, [$pending, ['project_id' => str_repeat('c', 32)] + $confirmed], 503);
expect_stop($target, [$pending, ['run_id' => 'e03bff3d-8568-4715-a282-d0422f0665c7'] + $confirmed], 503);
expect_stop($target, [['reason' => 'stale'] + $pending], 409);
expect_stop($target, [['reason' => 'unavailable'] + $pending], 503);
expect_stop($target, [$confirmed], 200);
