<?php
declare(strict_types=1);
require_once __DIR__ . '/../backend/versions.php';

function checkVersion(bool $ok, string $test): void {
    if (!$ok) { fwrite(STDERR, "FAIL: $test\n"); exit(1); }
}

$sha = str_repeat('a', 40);
$index = str_repeat('b', 64);
$core = ['schema' => 1, 'version' => '0.2.0', 'source' => 'git', 'revision' => $sha, 'indexSha256' => $index];
checkVersion(devstack_core_version(json_encode($core), $index) === ['version'=>'0.2.0','source'=>'git','revision'=>$sha], 'clean Core');
foreach (['modified','unknown'] as $source) {
    $data = array_replace($core, ['source' => $source, 'revision' => null]);
    checkVersion(devstack_core_version(json_encode($data), $index) === ['version'=>'0.2.0','source'=>$source,'revision'=>null], $source);
}
foreach ([null, '{', '[]', json_encode(array_replace($core, ['revision' => 'bad'])), json_encode(array_replace($core, ['version' => '<tag>']))] as $data) {
    checkVersion(devstack_core_version($data, $index)['version'] === null, 'legacy or invalid Core');
}
checkVersion(devstack_core_version(json_encode($core), str_repeat('c', 64))['version'] === null, 'index replaced outside Core deployment');
$msix = ['status'=>'installed','version'=>'5.0.4.3','checkedAt'=>200];
checkVersion(devstack_widgets_version(json_encode($msix), 329) === $msix, 'independent MSIX version');
checkVersion(devstack_widgets_version(json_encode($msix), 381) === ['status'=>'stale','checkedAt'=>200], 'stale version excluded');
checkVersion(devstack_widgets_version('{"status":"absent","checkedAt":200}', 200) === ['status'=>'absent','checkedAt'=>200], 'verified absence');
foreach ([null, '{', '{"status":"installed","version":"1.0.2.100000","checkedAt":200}', '{"status":"absent","checkedAt":700}'] as $data) {
    checkVersion(devstack_widgets_version($data, 200) === ['status'=>'unavailable'], 'unavailable widgets');
}
echo "Version metadata checks passed.\n";
