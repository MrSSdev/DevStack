<?php
declare(strict_types=1);
require __DIR__ . '/../backend/paperclip-admin.php';

final class SetupReply extends RuntimeException {
    public function __construct(public int $status, public array $payload) {}
}
function devstack_ai_admin(): bool { return $GLOBALS['administrator']; }
function devstack_is_panel_origin(?string $origin): bool { return $origin === 'https://devstack.local'; }
function devstack_rpc(string $op, array $data): array {
    $GLOBALS['calls'][] = [$op, $data];
    if ($GLOBALS['reply'] === null) throw new RuntimeException('private');
    return $GLOBALS['reply'] + ['private' => 'private'];
}
function check_setup(array $input, int $status, ?array $expected = null,
                     ?string $origin = 'https://devstack.local'): void {
    $GLOBALS['calls'] = [];
    try {
        devstack_paperclip_agent_setup($input, $origin, static function(int $code, array $body): never {
            throw new SetupReply($code, $body);
        });
    } catch (SetupReply $out) {
        $calls = $expected === null ? [] : [['paperclip_admin_agent_setup', $input]];
        if ($GLOBALS['calls'] !== $calls || $out->status !== $status ||
            ($expected === null ? ($out->payload['ok'] ?? null) !== false :
                $out->payload !== ['ok' => true, 'result' => $expected])) {
            throw new RuntimeException('Unexpected response for ' . $input['action']);
        }
    }
}
$company = 'e5496ae1-32c3-44ca-b274-08d3650c5232';
$id = 'e5496ae1-32c3-44ca-b274-08d3650c5233';
$choice = ['label' => 'OpenAI', 'mode' => 'shared', 'target' => str_repeat('b', 64), 'revision' => str_repeat('a',64)];
$list = ['action' => 'list', 'company' => $company];
$preview = ['action' => 'preview', 'agent' => $id] + $list;
$status = ['action' => 'status', 'target' => $choice['target']] + $preview;
$finish = ['action' => 'finish', 'revision' => $choice['revision']] + $status;
$unknown = ['state' => 'unconfirmed'];
$administrator = false;
check_setup($list, 403);
check_setup($finish, 403);
$administrator = true;
check_setup($finish, 403, null, null);
check_setup($finish, 403, null, 'https://paperclip.local');
check_setup(['agent' => $id . '/other'] + $finish, 422);
check_setup($finish + ['role' => 'qa'], 422);
check_setup(['action' => 'finish'] + $status, 422);
check_setup(['target' => 'invalid'] + $finish, 422);
check_setup(['action' => 'hire'] + $finish, 422);
$draft = ['id' => $id, 'name' => 'Anna', 'role' => 'general'];
$reply = ['state' => 'drafts', 'drafts' => [$draft + ['adapterConfig' => 'private']]];
check_setup($list, 200, ['state' => 'drafts', 'drafts' => [$draft]]);
$reply['drafts'][] = $draft;
check_setup($list, 200, $unknown);
$reply = ['state' => 'preview', 'name' => 'Anna', 'role' => 'general', 'model' => 'test-model',
          'approval' => true, 'bound' => true, 'choices' => [$choice + ['grantId' => 'private']]];
check_setup($preview, 200, array_replace($reply, ['choices' => [$choice]]));
$reply['choices'][] = $choice;
check_setup($preview, 200, $unknown);
foreach (['ready', 'approval', 'approval_missing', 'conflict', 'verifying', 'failed'] as $state) {
    $reply = ['state' => $state];
    check_setup($finish, 200, $reply);
    check_setup($status, 200, $reply);
}
$reply = ['state' => 'ready'];
check_setup($finish + ['instructions' => 'demo'], 200, $reply);
check_setup($finish + ['instructions' => str_repeat('a', 3001)], 422);
check_setup($preview + ['instructions' => 'demo'], 422);
check_setup($list, 200, $unknown);
$reply = null;
check_setup($finish, 200, $unknown);
echo "Paperclip agent setup contract OK\n";

function check_panel(array $input, int $status, ?array $expected = null,
                     ?string $origin = 'https://devstack.local'): void {
    $GLOBALS['calls'] = [];
    try {
        devstack_paperclip_panel($input, $origin, static function(int $code, array $body): never {
            throw new SetupReply($code, $body);
        });
    } catch (SetupReply $out) {
        $calls = $expected === null ? [] : [['paperclip_admin_panel', $input]];
        if ($GLOBALS['calls'] !== $calls || $out->status !== $status ||
            ($expected === null ? ($out->payload['ok'] ?? null) !== false :
                $out->payload !== ['ok' => true, 'result' => $expected]) ||
            str_contains(json_encode($out->payload), 'private')) {
            throw new RuntimeException('Unexpected panel reply');
        }
    }
}
$key = ['action' => 'key-create', 'company' => $company, 'companyRevision' => str_repeat('a',64),
        'name' => 'Fixture', 'slug' => 'example', 'scope' => 'user', 'apiKey' => 'private', 'allAgents' => false];
$administrator = false;
check_panel($key, 403);
$administrator = true;
check_panel($key, 403, null, 'https://paperclip.local');
check_panel($key + ['path' => 'other'], 422);
check_panel(['action' => 'request'], 422);
check_panel(['allAgents' => 1] + $key, 422);
check_panel(['apiKey' => []] + $key, 422);
check_panel(['company' => $id . '/other'] + $key, 422);
check_panel(['action' => 'scope', 'company' => $company], 200, $unknown);
$_GET = ['other' => 1];
check_panel($key, 422);
$_GET = [];
$reply = ['state' => 'confirmed', 'apiKey' => 'private', 'company' => $id];
check_panel($key, 200, ['state' => 'confirmed']);
$reply = ['state' => 'scope', 'company' => $company];
check_panel($key, 200, $unknown);
check_panel(['action' => 'scope', 'company' => $id], 200, $unknown);
$scope = $reply + ['draftAdapters' => ['claude_local', 'cursor'], 'runnerDrafts' => ['claude_local'],
                  'localModels' => [['id' => str_repeat('b', 64), 'model' => 'demo', 'name' => 'Local']]];
$reply = $scope + ['apiKey' => 'private'];
check_panel(['action' => 'scope', 'company' => $company], 200, $scope);
$reply = null;
check_panel($key, 200, $unknown);
$draftInput = ['action'=>'agent-draft', 'company'=>$company, 'companyRevision'=>str_repeat('e',64),
               'agent'=>$id, 'name'=>'Demo', 'role'=>'qa', 'manager'=>null, 'budget'=>0, 'title'=>'',
               'adapter'=>'claude_local', 'model'=>'demo', 'connection'=>null];
$reply = ['state'=>'saved'];
check_panel($draftInput, 200, $reply);
check_panel($draftInput + ['runner'=>'legacy'], 422);
check_panel($draftInput + ['adapterConfig'=>[]], 422);
$reply = ['state'=>'models', 'adapter'=>'claude_local', 'company'=>$company, 'models'=>['demo']];
check_panel(['action'=>'models', 'company'=>$company, 'adapter'=>'claude_local'], 200, $reply);
check_panel(['action'=>'models', 'company'=>$id, 'adapter'=>'claude_local'], 200, $unknown);
echo "Paperclip panel contract OK\n";
