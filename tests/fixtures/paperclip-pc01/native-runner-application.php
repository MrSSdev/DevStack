<?php

declare(strict_types=1);

if (($argv[1] ?? '') === 'npm-child') {
    $workspace = __DIR__;
    if (file_get_contents($workspace . '/pc01-codex.txt') !== "after\n"
        || file_exists('/state/home/private-state.canary')
        || file_exists('/run/devstack-paperclip.sock')
        || getenv('OPENAI_API_KEY') !== false) {
        exit(1);
    }

    $git = proc_open(['/usr/bin/git', 'diff', '--no-index', '--',
        $workspace . '/pc01-codex-before.txt', $workspace . '/pc01-codex.txt'],
        [0 => ['file', '/dev/null', 'r'], 1 => ['pipe', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes);
    if (!is_resource($git)) {
        exit(1);
    }
    $diff = stream_get_contents($pipes[1]);
    fclose($pipes[1]);
    exit(proc_close($git) === 1 && str_contains($diff, "\n-before\n+after\n") ? 0 : 1);
}

$test = proc_open(['/usr/bin/npm', '--prefix', __DIR__ . '/pc01-native-test', 'test', '--offline', '--silent'],
    [0 => ['file', '/dev/null', 'r'], 1 => ['file', '/dev/null', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes);
if (!is_resource($test) || proc_close($test) !== 0) {
    exit(1);
}

echo str_repeat("pc01 application output row\n", 4096);
echo "pc01-codex-application-pass\n";
