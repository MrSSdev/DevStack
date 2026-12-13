<?php
declare(strict_types=1);
if (PHP_SAPI !== 'cli' || !function_exists('posix_geteuid') || posix_geteuid() !== 0) {
    fwrite(STDERR, "Run as root from the WSL terminal.\n");
    exit(1);
}
require_once __DIR__ . '/auth-store.php';
if ($argv === [__FILE__, '--change-current']) {
    // Fixed root-only RPC mode. Credentials are only in the anonymous input
    // pipe. Even errors go back as a fixed state, never as exception details.
    umask(0077);
    require_once __DIR__ . '/../security.php';
    try {
        $raw = stream_get_contents(STDIN, 4097);
        $body = is_string($raw) && strlen($raw) <= 4096 ? json_decode($raw, true, 8, JSON_THROW_ON_ERROR) : null;
        $state = is_array($body) ? devstack_rotate_admin_hash(
            '/etc/devstack', '/var/lib/devstack/admin-password-attempts.json', $body) : 'unconfirmed';
    } catch (Throwable) {
        $state = 'unconfirmed';
    }
    exit(match ($state) {
        'confirmed' => 0, 'incorrect-current' => 2, 'throttled' => 3, 'stale' => 4, 'busy' => 5, default => 1,
    });
}
if (count($argv) !== 1) exit(1);
function private_prompt(string $message): string {
    fwrite(STDOUT, $message);
    system('stty -echo');
    try {
        $value = rtrim((string) fgets(STDIN), "\r\n");
    } finally {
        system('stty echo');
        fwrite(STDOUT, "\n");
    }
    return $value;
}
$one = private_prompt('Nowe haslo do panelu DevStack: ');
$two = private_prompt('Powtorz haslo: ');
if ($one !== $two || strlen($one) < 14 || strlen($one) > 200) {
    fwrite(STDERR, "Hasla musza byc jednakowe i miec od 14 do 200 bajtow.\n");
    exit(1);
}
$hash = password_hash($one, PASSWORD_ARGON2ID);
if ($hash === false) {
    fwrite(STDERR, "Cannot hash password.\n");
    exit(1);
}
try {
    $written = devstack_auth_lock('/etc/devstack', static function($lock, int $group) use ($hash) {
        devstack_auth_replace($lock, $group, '/etc/devstack/auth.hash', $hash . "\n");
        return true;
    });
    if ($written !== true) throw new RuntimeException('Administrator store busy.');
} catch (Throwable) {
    fwrite(STDERR, "Cannot save password hash.\n");
    exit(1);
}
fwrite(STDOUT, "Haslo panelu zapisane (Argon2id).\n");
