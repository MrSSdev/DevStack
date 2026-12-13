<?php
declare(strict_types=1);

function devstack_auth_lock(string $dir, callable $action): mixed
{
    if (!function_exists('posix_geteuid') || posix_geteuid() !== 0 || realpath($dir) !== $dir) {
        throw new RuntimeException('Invalid administrator store.');
    }
    // Lock the stable directory inode, shared by every password and mode
    // writer. The password file itself is replaced rather than truncated.
    $lock = @fopen($dir, 'rb');
    if ($lock === false) throw new RuntimeException('Administrator store unavailable.');
    try {
        $st = fstat($lock);
        if (!$st || $st['uid'] !== 0 || ($st['mode'] & 0170022) !== 0040000) {
            throw new RuntimeException('Unprotected administrator store.');
        }
        if (!flock($lock, LOCK_EX | LOCK_NB)) return 'busy';
        return $action($lock, $st['gid']);
    } finally {
        fclose($lock);
    }
}

function devstack_auth_replace($lock, int $group, string $path, #[\SensitiveParameter] string $value): void
{
    clearstatcache(true, $path);
    $old = @lstat($path);
    if ($old !== false && ($old['uid'] !== 0 || $old['gid'] !== $group || $old['nlink'] !== 1 ||
        ($old['mode'] & 0177777) !== 0100640)) {
        throw new RuntimeException('Unprotected existing administrator file.');
    }
    $temp = @tempnam(dirname($path), '.auth-');
    if ($temp === false) throw new RuntimeException('Cannot stage administrator file.');
    try {
        if (dirname($temp) !== dirname($path) || !chgrp($temp, $group) || !chmod($temp, 0640)) {
            throw new RuntimeException('Cannot protect staged administrator file.');
        }
        $file = fopen($temp, 'wb');
        if ($file === false) throw new RuntimeException('Cannot open staged administrator file.');
        try {
            if (fwrite($file, $value) !== strlen($value) || !fflush($file) || !fsync($file)) {
                throw new RuntimeException('Cannot persist staged administrator file.');
            }
        } finally {
            fclose($file);
        }
        if (!rename($temp, $path)) throw new RuntimeException('Cannot activate administrator file.');
        if (!fsync($lock)) throw new RuntimeException('Administrator file activation could not be confirmed.');
    } finally {
        if (is_file($temp)) unlink($temp);
    }
}

function devstack_rotate_admin_hash(string $dir, string $limit, #[\SensitiveParameter] array $payload): string
{
    $binding = $payload['binding'] ?? null;
    unset($payload['binding']);
    if (!is_string($binding) || !preg_match('/\A[0-9a-f]{64}\z/', $binding) || !devstack_password_change_input($payload)) {
        return 'stale';
    }
    return devstack_auth_lock($dir, static function($lock, int $group) use ($dir, $limit, $binding, $payload): string {
        $current = devstack_login_binding(explicit: true, dir: $dir);
        if ($current === null || !hash_equals($current, $binding)) return 'stale';
        if (!devstack_login_limit(reserve: true, path: $limit)) return 'throttled';
        $hash = @file_get_contents($dir . '/auth.hash', false, null, 0, 1025);
        if (!is_string($hash) || !password_verify($payload['current_password'], trim($hash))) return 'incorrect-current';
        $next = password_hash($payload['new_password'], PASSWORD_ARGON2ID);
        devstack_auth_replace($lock, $group, $dir . '/auth.hash', $next . "\n");
        devstack_login_limit(reset: true, path: $limit);
        return 'confirmed';
    });
}
