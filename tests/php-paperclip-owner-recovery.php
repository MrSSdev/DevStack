<?php
declare(strict_types=1);
require __DIR__ . '/../backend/paperclip-admin.php';

final class OwnerRecoveryReply extends RuntimeException {
    public function __construct(public int $status, public array $payload) {}
}
$admin = true;
$throttle = true;
$verified = 0;
$rpcCalls = [];
$rpcReply = ['state' => 'confirmed'];
function devstack_ai_admin(): bool { return $GLOBALS['admin']; }
function devstack_is_panel_origin(?string $origin): bool { return $origin === 'https://devstack.local'; }
function devstack_password_valid(string $password): bool {
    $GLOBALS['verified']++;
    return $password === 'fixture-current-devstack';
}
function devstack_login_limit(bool $failure = false, bool $reset = false, bool $reserve = false): bool {
    if (!$reset && !$reserve) throw new LogicException('recovery must reserve an attempt');
    return $GLOBALS['throttle'];
}
function devstack_rpc(string $op, array $data): array {
    $GLOBALS['rpcCalls'][] = [$op, $data];
    return $GLOBALS['rpcReply'];
}
function owner_recovery_expect(int $status, array $body, string $origin = 'https://devstack.local'): array {
    try {
        devstack_paperclip_recover_owner($body, $origin, static function(int $code, array $payload): never {
            throw new OwnerRecoveryReply($code, $payload);
        });
    } catch (OwnerRecoveryReply $response) {
        if ($response->status !== $status) throw new RuntimeException('Unexpected owner recovery status');
        $encoded = json_encode($response->payload, JSON_THROW_ON_ERROR);
        foreach (['fixture-current-devstack', 'fixture-new-paperclip', 'new.owner@example.test'] as $private) {
            if (stripos($encoded, $private) !== false) throw new RuntimeException('Sensitive response');
        }
        return $response->payload;
    }
}
$body = ['devstack_password' => 'fixture-current-devstack', 'email' => 'New.Owner@example.test',
         'new_password' => 'fixture-new-paperclip'];
owner_recovery_expect(403, $body, 'https://attacker.example.test');
$admin = false;
owner_recovery_expect(403, $body);
$admin = true;
owner_recovery_expect(422, $body + ['owner_user_id' => 'untrusted-selector']);
owner_recovery_expect(422, array_replace($body, ['new_password' => str_repeat('🔒', 65)]));
$throttle = false;
owner_recovery_expect(429, $body);
$throttle = true;
owner_recovery_expect(401, array_replace($body, ['devstack_password' => 'incorrect']));
if ($verified !== 1 || $rpcCalls !== []) throw new RuntimeException('An unauthorised request reached the helper');
$success = owner_recovery_expect(200, $body);
if ($success !== ['ok' => true, 'result' => ['state' => 'confirmed']] ||
    $rpcCalls !== [['paperclip_admin_recover_owner', [
        'devstack_password' => 'fixture-current-devstack', 'email' => 'new.owner@example.test',
        'new_password' => 'fixture-new-paperclip',
    ]]]) throw new RuntimeException('Wrong fixed helper payload/receipt');
$rpcReply = ['state' => 'confirmed', 'email' => 'extra'];
owner_recovery_expect(503, $body);
$rpcReply = ['state' => 'fresh-auth-required'];
owner_recovery_expect(401, $body);
$rpcReply = ['state' => 'throttled'];
owner_recovery_expect(429, $body);
echo "Paperclip owner recovery handler PASS\n";
