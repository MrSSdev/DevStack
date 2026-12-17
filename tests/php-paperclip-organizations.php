<?php
declare(strict_types=1);
require __DIR__ . '/../backend/paperclip-admin.php';

final class OrganizationReply extends RuntimeException {
    public function __construct(public int $status, public array $payload) {}
}
function devstack_ai_admin(): bool { return $GLOBALS['administrator']; }
function devstack_is_panel_origin(?string $origin): bool { return $origin === 'https://devstack.local'; }
function devstack_rpc(string $op, array $data): array {
    $GLOBALS['calls'][] = [$op, $data];
    if ($GLOBALS['reply'] === null) throw new RuntimeException('internal diagnostic');
    return $GLOBALS['reply'] + ['private' => 'internal diagnostic'];
}
function check_organizations(?array $change, int $status, ?array $expected = null,
                             ?string $origin = 'https://devstack.local'): void {
    $GLOBALS['calls'] = [];
    try {
        devstack_paperclip_organizations($change, $origin, static function(int $code, array $payload): never {
            throw new OrganizationReply($code, $payload);
        });
    } catch (OrganizationReply $output) {
        $calls = $expected === null ? [] : [['paperclip_admin_organizations', $change ?? []]];
        if ($GLOBALS['calls'] !== $calls || $output->status !== $status ||
            ($expected === null ? ($output->payload['ok'] ?? null) !== false :
                $output->payload !== ['ok' => true, 'result' => $expected])) {
            throw new RuntimeException('Unexpected organization request or response for ' . ($change['action'] ?? 'list'));
        }
    }
}

$company = ['id' => 'e5496ae1-32c3-44ca-b274-08d3650c5232', 'name' => 'Łódź', 'prefix' => 'TEST',
            'revision' => str_repeat('b', 64), 'source' => 'manual', 'active' => true, 'mapped' => false];
$catalogue = ['state' => 'ready', 'revision' => str_repeat('a', 64), 'companies' => [$company]];
$attach = ['action' => 'attach', 'company' => $company['id'], 'company_revision' => $company['revision'],
           'revision' => $catalogue['revision']];
$detach = ['action' => 'detach'] + $attach;
$administrator = false;
check_organizations(null, 403);
check_organizations($attach, 403);
$administrator = true;
check_organizations(null, 403, null, 'https://paperclip.local');
check_organizations($attach, 403, null, null);
check_organizations($detach, 403, null, 'https://paperclip.local');
$_GET = ['action' => 'detach'];
check_organizations(null, 422);
$_GET = [];
$_SERVER['QUERY_STRING'] = 'ignored=1';
check_organizations(null, 422);
unset($_SERVER['QUERY_STRING']);
$_SERVER['CONTENT_LENGTH'] = '1';
check_organizations(null, 422);
unset($_SERVER['CONTENT_LENGTH']);
check_organizations([], 422);
check_organizations($attach + ['project_id' => $company['id']], 422);
foreach (array_keys($attach) as $key) {
    check_organizations(array_diff_key($attach, [$key => true]), 422);
    check_organizations([$key => []] + $attach, 422);
    check_organizations([$key => $attach[$key] . "\n"] + $attach, 422);
}
check_organizations(['action' => 'other'] + $attach, 422);
check_organizations(['company' => '00000000-0000-0000-0000-000000000000'] + $attach, 422);
check_organizations(['revision' => str_repeat('g', 64)] + $attach, 422);

$reply = array_replace($catalogue, ['companies' => []]);
check_organizations(null, 200, $reply, null);
$second = array_replace($company, ['id' => 'ce35ec1f-8710-46a5-a27c-93b779ab50c9', 'prefix' => 'OTHER']);
$reply = array_replace($catalogue, ['companies' => [$company, $second]]);
check_organizations(null, 200, $reply);
foreach (['none','manual','project','default'] as $source) {
    $row = array_replace($company, ['source' => $source, 'mapped' => $source === 'project']);
    $reply = ['companies' => [$row + ['private' => 'internal diagnostic']]] + $catalogue;
    check_organizations(null, 200, array_replace($catalogue, ['companies' => [$row]]));
}
$local = array_replace($company, ['active' => false, 'name' => 'Organizacja niedostępna', 'prefix' => 'ID-e5496ae1']);
$reply = array_replace($catalogue, ['companies' => [$local], 'localOnly' => true]);
check_organizations(null, 200, $reply);
$unconfirmed = ['state' => 'unconfirmed'];
foreach ([['revision' => null], ['localOnly' => true], ['localOnly' => null], ['localOnly' => 'yes'], ['companies' => null],
          ['companies' => [$company, ['prefix' => 'test'] + $second]],
          ['companies' => [['source' => 'none', 'mapped' => true] + $company]],
          ['companies' => [['source' => 'project', 'mapped' => false] + $company]],
          ['companies' => [$company, $company]], ['companies' => [$company, false]]] as $invalid) {
    $reply = $invalid + $catalogue;
    check_organizations(null, 200, $unconfirmed);
}
foreach (['id' => '', 'name' => ' ', 'prefix' => 'a/b', 'revision' => 'abc', 'source' => 'foreign',
          'active' => 1, 'mapped' => null] as $key => $invalid) {
    $reply = ['companies' => [[$key => $invalid] + $company]] + $catalogue;
    check_organizations(null, 200, $unconfirmed);
}
foreach (['offline','denied','blocked','connect','unconfirmed','confirmed','stale','mapped','busy'] as $state) {
    $reply = ['state' => $state];
    check_organizations(null, 200, in_array($state, ['confirmed','stale','mapped','busy'], true) ? $unconfirmed : $reply);
    check_organizations($attach, 200, $reply);
    check_organizations($detach, 200, $reply);
}
foreach ([null, ['state' => 'unknown'], ['state' => 'ready']] as $reply) {
    check_organizations(null, 200, $unconfirmed);
    check_organizations($detach, 200, $unconfirmed);
}
echo "Native organization catalogue and owner actions OK\n";
