<?php
declare(strict_types=1);

function devstack_version_record(string $path): ?string {
    if (is_link($path) || !is_file($path)) return null;
    $raw = @file_get_contents($path, false, null, 0, 512);
    return is_string($raw) && strlen($raw) < 512 ? $raw : null;
}

function devstack_core_version(?string $raw, string|false $indexDigest): array {
    $data = $raw === null ? null : json_decode($raw, true, 4);
    $version = $data['version'] ?? null;
    $source = $data['source'] ?? null;
    $revision = $data['revision'] ?? null;
    $validVersion = is_string($version) && strlen($version) <= 80 && preg_match(
        '~\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\z~',
        $version
    );
    if (is_array($data) && count($data) === 5 && ($data['schema'] ?? null) === 1 &&
        is_string($indexDigest) && ($data['indexSha256'] ?? null) === $indexDigest &&
        array_key_exists('revision', $data) && $validVersion &&
        ($source === 'git' ? is_string($revision) && preg_match('~\A[a-f0-9]{40}\z~', $revision) :
            in_array($source, ['modified', 'unknown'], true) && $revision === null)) {
        return ['version' => $version, 'source' => $source, 'revision' => $revision];
    }
    return ['version' => null, 'source' => 'unknown', 'revision' => null];
}

function devstack_widgets_version(?string $raw, int $now): array {
    $data = $raw === null ? null : json_decode($raw, true, 4);
    $checkedAt = $data['checkedAt'] ?? null;
    $status = $data['status'] ?? null;
    $version = $data['version'] ?? null;
    if (!is_int($checkedAt) || $checkedAt < 1 || $checkedAt > $now + 5 ||
        !in_array($status, ['installed', 'absent', 'unavailable'], true)) return ['status' => 'unavailable'];
    if ($status === 'installed' && (!is_string($version) ||
        !preg_match('~\A(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}\z~', $version) ||
        max(array_map('intval', explode('.', $version))) > 65535)) return ['status' => 'unavailable'];
    if ($now - $checkedAt > 180) return ['status' => 'stale', 'checkedAt' => $checkedAt];
    return $status === 'installed' ? compact('status', 'version', 'checkedAt') : compact('status', 'checkedAt');
}
