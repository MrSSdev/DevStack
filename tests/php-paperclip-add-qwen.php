<?php
declare(strict_types=1);
require __DIR__ . '/../backend/paperclip-admin.php';

final class HireReply extends Exception {
    public function __construct(public int $status, public array $payload) {}
}
function devstack_ai_admin(): bool { return $GLOBALS['administrator']; }
function devstack_is_panel_origin(?string $origin): bool { return $origin === 'https://devstack.local'; }
function devstack_rpc(string $op, array $data): array {
    $GLOBALS['calls'][] = [$op, $data];
    if (!$GLOBALS['reply']) throw new RuntimeException('internal diagnostic');
    return ['state' => $GLOBALS['reply'], 'private' => 'internal diagnostic'];
}
function check_hire(array $input, int $code, ?string $state = null, ?string $origin = 'https://devstack.local'): void {
    $GLOBALS['calls'] = [];
    try {
        devstack_paperclip_add_qwen($input, $origin, static function(int $status, array $body): never {
            throw new HireReply($status, $body);
        });
    } catch (HireReply $output) {
        $calls = $state ? [['paperclip_admin_add_qwen', $input]] : [];
        if ($GLOBALS['calls'] !== $calls || $output->status !== $code ||
            ($state && $output->payload !== ['ok' => true, 'result' => ['state' => $state]]) ||
            (!$state && $output->payload['ok'] !== false)) {
            throw new RuntimeException('Unexpected Qwen hire or response');
        }
    }
}
$input = ['company' => '8a561966-b475-4cc7-849e-52e5067bf23d', 'company_revision' => str_repeat('b', 64)];
$administrator = false;
check_hire($input, 403);
$administrator = true;
check_hire($input, 403, null, null);
check_hire($input, 403, null, 'https://paperclip.local');
check_hire($input + ['adapterConfig' => []], 422);
check_hire(['company' => []] + $input, 422);
check_hire(['company_revision' => ''] + $input, 422);
foreach (['added','approval','existing','offline','stale','unsupported','conflict'] as $reply) {
    check_hire($input, 200, $reply);
}
foreach (['unexpected','unconfirmed',null] as $reply) check_hire($input, 200, 'unconfirmed');
echo "Paperclip Qwen hire, local administrator and response filtering OK\n";
