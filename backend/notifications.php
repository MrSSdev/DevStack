<?php
declare(strict_types=1);

// Report the configured local transport, not whether Windows displayed a
// banner. A missing, malformed or unsafe opt-in must never select a fallback.
function devstack_windows_notification_since(): ?int
{
    $path = '/etc/devstack/windows-local-notifications';
    clearstatcache(true, $path);
    $stat = @lstat($path);
    if (!is_array($stat) || ($stat['mode'] & 0170000) !== 0100000 ||
        $stat['uid'] !== 0 || ($stat['mode'] & 0022) !== 0 || $stat['size'] > 512) return null;
    $value = @file_get_contents($path, false, null, 0, 513);
    if (!is_string($value) || rtrim($value, "\r\n") !== '/mnt/c/DevStack/LocalNotifications/DevStack.Notifications.exe') return null;
    return (int)$stat['mtime'];
}

// Single-workstation event journal. It is private to the existing unprivileged
// panel account, never served as a file, and independent of Mailpit/project data.
final class DevStackNotices
{
    public const CATEGORIES = ['mail', 'project', 'installer', 'service', 'settings'];
    public const LIMIT = 200;
    // One registration per authenticated POST. Safe fixed metadata, never
    // raw request bodies. Columns: category, destination, success title,
    // error title, Windows eligibility, project scope, public RPC message.
    public const POST_OPERATIONS = [
        '/api/github/connect' => ['settings', '/#/extensions/github', 'Rozpoczęto łączenie z GitHub', 'Łączenie z GitHub', false, 'none', false],
        '/api/github/disconnect' => ['settings', '/#/extensions/github', 'Rozłączono GitHub w DevStack', 'Rozłączanie GitHub', false, 'none', false],
        '/api/github/project' => ['project', '/#/projects', 'Zapisano dostęp do GitHub', 'Zmiana dostępu do GitHub', false, 'project', false],
        '/api/github/approval' => ['project', '/#/projects', 'Zapisano decyzję o zapisie w GitHub', 'Decyzja o zapisie w GitHub', false, 'project', false],
        '/api/qwen' => ['project', '/#/extensions/qwen', 'Obsłużono żądanie llama.cpp', 'Serwer llama.cpp', false, 'none', false],
        '/api/paperclip/admin/projects' => ['project', '/#/projects', 'Paperclip · obsłużono żądanie', 'Zmiana ustawień Paperclip', false, 'none', false],
        '/api/paperclip/admin/maintenance' => ['project', '/#/extensions/local-ai', 'Potwierdzono zmianę blokady Paperclip', 'Zmiana blokady Paperclip', false, 'none', false],
        '/api/paperclip/admin/mapping' => ['project', '/#/extensions/local-ai', 'Potwierdzono powiązanie projektu Paperclip', 'Zmiana powiązania projektu Paperclip', false, 'none', false],
        '/api/paperclip/admin/access' => ['project', '/#/extensions/local-ai', 'Potwierdzono zmianę limitu Paperclip', 'Zmiana limitu Paperclip', false, 'none', false],
        '/api/paperclip/admin/stop' => ['project', '/#/extensions/local-ai', 'Potwierdzono wynik zakończenia uruchomienia Paperclip', 'Zatrzymywanie uruchomienia Paperclip', false, 'none', false],
        '/api/ai/profile' => ['project', '/#/extensions/local-ai', 'Potwierdzono przydział AI', 'Zmiana przydziału AI', false, 'none', false],
        '/api/ai/stop' => ['project', '/#/extensions/local-ai', 'Zatrzymano sesję AI', 'Zatrzymywanie sesji AI', false, 'none', false],
        '/api/projects' => ['project', '/#/projects', 'Projekt utworzony', 'Tworzenie projektu', true, 'project', true],
        '/api/projects/delete' => ['project', '/#/projects', 'Projekt usunięty', 'Usuwanie projektu', true, 'deleted-project', true],
        '/api/config' => ['project', '/#/projects', 'Zapisano konfigurację Nginx', 'Zapis konfiguracji Nginx', true, 'project', true],
        '/api/config/full' => ['project', '/#/projects', 'Zapisano konfigurację Nginx', 'Zapis konfiguracji Nginx', true, 'project', true],
        '/api/projects/test-db' => ['project', '/#/projects', 'Sprawdzono połączenie z bazą', 'Test połączenia z bazą', false, 'project', true],
        '/api/projects/local-git' => ['project', '/#/projects', 'Utworzono lokalne repozytorium Git', 'Inicjalizacja Git', false, 'project', true],
        '/api/engines/:engine' => ['installer', '/#/projects', 'Operacja instalatora', 'Operacja instalatora', true, 'project', false],
        '/api/services/control' => ['service', '/#/dashboard', 'Polecenie usługi przyjęte', 'Sterowanie usługą', true, 'none', false],
        '/api/services/autostart' => ['settings', '/#/dashboard', 'Zapisano autostart usługi', 'Zapis autostartu usługi', false, 'none', false],
        '/api/ca/wsl' => ['settings', '/#/settings', 'Certyfikat CA w WSL', 'Kopiowanie certyfikatu CA do WSL', false, 'none', false],
        '/api/extensions/instructions' => ['project', '/#/projects', 'Przyjęto synchronizację instrukcji', 'Synchronizacja instrukcji', false, 'none', false],
        '/api/preferences' => ['settings', '/#/settings', 'Zapisano ustawienia', 'Zapis ustawień', false, 'none', false],
        '/api/widget/services' => ['settings', '/#/settings', 'Zapisano ustawienia', 'Zapis ustawień', false, 'none', false],
        '/api/mail/delete' => ['mail', '/#/mail', 'Usunięto wiadomości', 'Usuwanie wiadomości', false, 'none', false],
        '/api/mail/delete-many' => ['mail', '/#/mail', 'Usunięto wiadomości', 'Usuwanie wiadomości', false, 'none', false],
        '/api/mail/clear' => ['mail', '/#/mail', 'Opróżniono skrzynkę', 'Usuwanie wiadomości', false, 'none', false],
    ];
    // Explicit non-journal exceptions, not a prefix-based bypass.
    public const POST_LOCAL = [
        '/api/login' => 'Session lifecycle; not a journal operation.',
        '/api/logout' => 'Session lifecycle; not a journal operation.',
        '/api/admin/change-password' => 'Sensitive local credential operation; never journal.',
        '/api/reveal' => 'Sensitive credential disclosure; no persistent event.',
        '/api/projects/database-owner' => 'One-time owner credential. Never journal.',
        '/api/paperclip/admin/recover-owner' => 'Sensitive local credential operation; never journal.',
        '/api/paperclip/admin/panel' => 'Private Board administration. No provider credentials in notices.',
        '/api/paperclip/admin/add-qwen' => 'Show the hire or pending approval only in the requesting owner dialog.',
        '/api/paperclip/admin/agent-setup' => 'Keep draft selection and qualification in the owner panel.',
        '/api/paperclip/admin/organizations' => 'Keep Native organization decisions in the requesting owner panel.',
        '/api/notifications/poll' => 'Read/acknowledgement and presence; avoid recursive events.',
        '/api/notifications/leave' => 'Presence transport.',
        '/api/notifications/ack' => 'Direct-toast delivery acknowledgement.',
        '/api/notifications/manage' => 'Reading/deleting the journal must not create another event.',
        '/api/notifications/categories' => 'Notification delivery settings; no self-notification.',
        '/api/notifications/unsubscribe' => 'Legacy subscription cleanup.',
        '/api/notifications/push-key' => 'Retired transport; returns 410.',
        '/api/notifications/subscribe' => 'Retired transport; returns 410.',
    ];

    public static function operationKey(string $path): ?string
    {
        if (isset(self::POST_OPERATIONS[$path]) && $path !== '/api/engines/:engine') return $path;
        if (preg_match('~^/api/engines/[a-z][a-z0-9-]{1,39}$~D', $path)) return '/api/engines/:engine';
        return null;
    }
    public static function postPolicy(string $path): ?string
    {
        if (self::operationKey($path)!==null) return 'journal';
        if (isset(self::POST_LOCAL[$path])) return 'local';
        return null;
    }
    public static function installerOperation(string $path, array $body): bool
    {
        return self::operationKey($path)==='/api/engines/:engine' ||
            ($path==='/api/projects' && ($body['engine']??'none')!=='none');
    }

    private const CLIENT_LEASE_SECONDS = 90;
    // A document ID is never reused after pagehide. Retain a bounded close
    // marker well beyond ordinary in-flight HTTP request lifetimes.
    private const CLOSED_CLIENT_SECONDS = 86400;
    private PDO $db;

    public function __construct(string $path = '/var/lib/devstack-web/notifications.sqlite3')
    {
        $old = umask(0077);
        try {
            $this->db = new PDO('sqlite:' . $path, null, null, [
                PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
                PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
            ]);
            $this->db->exec('PRAGMA busy_timeout=4000');
            $this->db->exec("CREATE TABLE IF NOT EXISTS notices (
                id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                description TEXT NOT NULL, route TEXT NOT NULL, kind TEXT NOT NULL,
                created INTEGER NOT NULL, updated INTEGER NOT NULL,
                unread INTEGER NOT NULL DEFAULT 1, delivery TEXT NOT NULL DEFAULT 'pending',
                owner TEXT NOT NULL DEFAULT '', direct INTEGER NOT NULL DEFAULT 0,
                push INTEGER NOT NULL DEFAULT 1, revision TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS closed_clients (id TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS mail_seen (id TEXT PRIMARY KEY, stamp INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS job_tombstones (id TEXT PRIMARY KEY, stamp INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS service_results_seen (id TEXT PRIMARY KEY, stamp INTEGER NOT NULL);");
        } finally {
            umask($old);
        }
    }

    private function execute(string $sql, array $args = []): PDOStatement
    {
        $q = $this->db->prepare($sql);
        $q->execute($args);
        return $q;
    }
    private function atomic(callable $fn): mixed
    {
        $this->db->exec('BEGIN IMMEDIATE');
        try {
            $result = $fn();
            $this->db->exec('COMMIT');
            return $result;
        } catch (Throwable $e) {
            $this->db->exec('ROLLBACK');
            throw $e;
        }
    }
    private function meta(string $key, ?string $default = null): ?string
    {
        $row = $this->execute('SELECT value FROM metadata WHERE key=?', [$key])->fetch();
        return $row ? $row['value'] : $default;
    }
    private function setMeta(string $key, string $value): void
    {
        $this->execute('INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', [$key,$value]);
    }
    public static function client(mixed $value): string
    {
        return is_string($value) && preg_match('~^[a-f0-9]{32}$~D', $value) ? $value : '';
    }
    private static function validId(mixed $value): string
    {
        if (!is_string($value) || !preg_match('~^(?:op-[a-f0-9]{32}|job-[a-f0-9]{32}|mail-[A-Za-z0-9]{22}|batch-[a-f0-9]{32}|service-[a-f0-9]{32})$~D', $value)) {
            throw new InvalidArgumentException('Nieprawidłowe powiadomienie.');
        }
        return $value;
    }
    private static function clean(mixed $value, int $max = 360): string
    {
        if (!is_string($value)) return '';
        // Do not accept control characters or invalid UTF-8 from message data.
        $value = preg_replace('~[\x00-\x1f\x7f]~u', ' ', $value) ?? '';
        return mb_substr(trim($value), 0, $max, 'UTF-8');
    }
    private static function project(mixed $slug): string
    {
        return is_string($slug) && preg_match('~^[a-z][a-z0-9-]{1,39}$~D', $slug) ? $slug : '';
    }
    private function insert(string $id, string $category, string $title, string $description, string $route,
        string $kind, string $owner = '', bool $direct = false, bool $push = true, string $revision = ''): void
    {
        $now = time();
        $this->execute('INSERT OR IGNORE INTO notices
            (id,category,title,description,route,kind,created,updated,owner,direct,push,revision)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', [
                $id,$category,self::clean($title,100),self::clean($description),$route,$kind,$now,$now,
                $owner,(int)$direct,(int)$push,$revision,
            ]);
    }
    private function prune(): void
    {
        $this->execute('DELETE FROM clients WHERE expires<=?', [time()]);
        $this->execute('DELETE FROM closed_clients WHERE expires<=?', [time()]);
        $this->execute("INSERT OR IGNORE INTO job_tombstones SELECT id,? FROM notices WHERE id LIKE 'job-%' AND updated<? AND kind!='loading'",[time(),time()-30*86400]);
        $this->execute('DELETE FROM notices WHERE updated<? AND kind!=?', [time()-30*86400,'loading']);
        $this->execute("INSERT OR IGNORE INTO job_tombstones SELECT id,? FROM (SELECT id FROM notices ORDER BY updated DESC,id DESC LIMIT -1 OFFSET " . self::LIMIT . ") WHERE id LIKE 'job-%'",[time()]);
        $this->execute('DELETE FROM job_tombstones WHERE stamp<? AND id!=?', [time()-90*86400,'job-'.($this->meta('job')??'')]);
        $this->db->exec('DELETE FROM notices WHERE id IN (
            SELECT id FROM notices ORDER BY updated DESC,id DESC LIMIT -1 OFFSET ' . self::LIMIT . ')');
        // Delayed results are still in history; never replay a backlog as push.
        $this->execute("UPDATE notices SET delivery='history' WHERE delivery='pending' AND kind!='loading' AND updated<?", [time()-600]);
    }
    private function touch(string $client): bool
    {
        if ($client === '') return false;
        $now=time();
        // Only the authenticated notification poll renews presence. An older
        // request arriving after leave must not resurrect the closed document.
        return $this->execute('INSERT INTO clients(id,expires)
            SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM closed_clients WHERE id=? AND expires>?)
            ON CONFLICT(id) DO UPDATE SET expires=excluded.expires',
            [$client,$now+self::CLIENT_LEASE_SECONDS,$client,$now])->rowCount()===1;
    }
    private function isClosed(string $client): bool
    {
        return (bool)$this->execute('SELECT 1 FROM closed_clients WHERE id=? AND expires>?',[$client,time()])->fetchColumn();
    }
    private function closeClient(string $client): void
    {
        // Record even a leave that arrives before the first poll.
        $this->execute('INSERT INTO closed_clients(id,expires) VALUES(?,?)
            ON CONFLICT(id) DO UPDATE SET expires=excluded.expires',
            [$client,time()+self::CLOSED_CLIENT_SECONDS]);
        $this->execute('DELETE FROM clients WHERE id=?',[$client]);
    }
    public function leave(string $client): void
    {
        if ($client === '') return;
        $this->atomic(fn()=>$this->closeClient($client));
    }
    private function present(string $client): bool
    {
        return $client !== '' && (bool)$this->execute('SELECT 1 FROM clients WHERE id=? AND expires>?', [$client,time()])->fetchColumn();
    }
    private function anyPresent(): bool
    {
        return (bool)$this->execute('SELECT 1 FROM clients WHERE expires>? LIMIT 1', [time()])->fetchColumn();
    }
    private function row(string $id): array|false
    {
        return $this->execute('SELECT * FROM notices WHERE id=?', [$id])->fetch();
    }
    private static function publicRow(array $row): array
    {
        $result = ['id'=>$row['id'],'category'=>$row['category'],'title'=>$row['title'],
            'description'=>$row['description'],'route'=>$row['route'],'kind'=>$row['kind'],
            'created'=>(int)$row['created'],'updated'=>(int)$row['updated'],'unread'=>(bool)$row['unread']];
        if ($row['revision'] === 'github-request') {
            $result['section'] = 'github';
        } elseif ($row['revision'] === 'native-start-refusal') {
            $result['section'] = 'paperclip';
        } elseif (preg_match('~^instruction:([a-f0-9]{32})$~D', $row['revision'], $match)) {
            $result['receipt'] = $match[1];
        }
        return $result;
    }

    // Operation results are generated at the authenticated API boundary, not
    // supplied as arbitrary messages by a browser. Never store raw errors,
    // passwords, configuration, command output, verification URLs or bodies.
    public function operation(string $path, array $body, array $result, string $owner, bool $ok = true): ?string
    {
        $key = self::operationKey($path);
        if ($key===null) return null;
        [$category,$route,$successTitle,$errorTitle,$push,$scope,$publicMessage] = self::POST_OPERATIONS[$key];
        $slug = $scope==='none' ? '' : self::project($body['slug'] ?? null);
        $description = str_starts_with($key, '/api/github/') ? '' : $slug;
        $title = $ok ? $successTitle : $errorTitle;
        $kind = $ok ? 'success' : 'error';
        $receipt = '';
        if ($key === '/api/projects' || $key === '/api/engines/:engine') {
            $isEngine = self::installerOperation($path,$body);
            $job = $result['job_id'] ?? null;
            if ($ok && is_string($job) && preg_match('~^[a-f0-9]{32}$~D', $job)) {
                return $this->atomic(function () use ($job,$slug,$owner) {
                    $id = 'job-' . $job;
                    if ($this->execute('SELECT 1 FROM job_tombstones WHERE id=?',[$id])->fetchColumn()) return $id;
                    $this->insert($id,'installer',$slug!==''?'Instalacja projektu':'Instalator',
                        $slug,'/#/projects','loading',$owner,false,true,'accepted');
                    if ($owner!=='') $this->execute('UPDATE notices SET owner=? WHERE id=? AND kind=?',[$owner,$id,'loading']);
                    $this->setMeta('job', $job);
                    $this->prune();
                    return $id;
                });
            }
            if ($isEngine) {
                $title='Operacja instalatora';
                $category='installer';
            }
        } elseif ($key === '/api/services/control') {
            $service = $body['service'] ?? null;
            $action = $body['action'] ?? null;
            if (!is_string($service) || !preg_match('~^[a-z][a-z0-9-]{0,31}$~D',$service) ||
                !in_array($action,['start','stop','restart'],true)) return null;
            $description = $service . ' — ' . ['start'=>'uruchomienie','stop'=>'zatrzymanie','restart'=>'restart'][$action];
            if ($ok) $kind='info'; // Queue acknowledgement, not a verified systemd result.
        } elseif ($key === '/api/services/autostart') {
            $service = $body['service'] ?? null;
            $enabled = $body['enabled'] ?? null;
            if (!is_string($service) || !preg_match('~^[a-z][a-z0-9-]{0,31}$~D',$service) || !is_bool($enabled)) return null;
            $description=$service . ' — ' . ($enabled?'włączenie':'wyłączenie');
        } elseif ($key === '/api/extensions/instructions') {
            $extension = $body['extension'] ?? null;
            if (is_string($extension) && preg_match('~^[a-z][a-z0-9-]{0,39}$~D', $extension)) {
                $route = '/#/extensions/' . $extension;
            }
            if ($ok) {
                $kind = 'info';
                $receipt = self::client($result['receipt'] ?? null);
                if ($receipt !== '') {
                    $project = self::project($result['project_slug'] ?? null);
                    if ($project !== '') {
                        $route = '/#/project/' . $project;
                        $description = self::clean($result['project_name'] ?? '', 70) ?: $project;
                    }
                }
            }
        } elseif ($key === '/api/ca/wsl') {
            if ($body !== []) return null;
            $description=$ok?'Potwierdzono zaufanie do lokalnego CA DevStack.':'';
        }
        if (!$ok) $description .= ($description!==''?' · ':'') . 'Operacja nie powiodła się.';
        elseif ($publicMessage) {
            // Only explicitly allowlisted fixed daemon methods return a
            // public operation message. The default is fixed metadata only.
            $message=self::clean($result['message']??'',220);
            if ($message!=='') $description .= ($description!==''?' · ':'') . $message;
        }
        if ($slug!=='' && $scope==='project') $route='/#/project/'.$slug;
        return $this->atomic(function () use ($category,$title,$description,$route,$kind,$owner,$push,$receipt) {
            $id = 'op-' . ($receipt === '' ? bin2hex(random_bytes(16))
                : substr(hash('sha256', 'instruction-accepted:' . $receipt), 0, 32));
            $this->insert($id,$category,$title,$description,$route,$kind,$owner,true,$push,
                $receipt === '' ? '' : 'instruction:' . $receipt);
            $this->prune();
            return $id;
        });
    }

    private function observeJobInner(?array $job): ?string
    {
        $key=$job['id']??null;
        if (!is_string($key)||!preg_match('~^[a-f0-9]{32}$~D',$key)) return null;
        $state=$job['state']??'';
        if (!in_array($state,['preparing','scaffolding','configuring','migrating','checking','installing','updating','succeeded','failed'],true)) return null;
        $id='job-'.$key; $last=$this->meta('job'); $row=$this->row($id);
        $terminal=in_array($state,['succeeded','failed'],true);
        $slug=self::project($job['slug']??null);
        $title=$slug!==''?'Instalacja projektu':'Instalator';
        $description=($slug!==''?$slug.' · ':'').self::clean($job['message']??'',300);
        $route=$slug!==''?'/#/project/'.$slug:'/#/settings';
        $kind=$terminal?($state==='succeeded'?'success':'error'):'loading';
        if ($this->execute('SELECT 1 FROM job_tombstones WHERE id=?',[$id])->fetchColumn()) return $id;
        if ($last!==$key) {
            $this->setMeta('job',$key);
            // First activation must not announce the old, already completed job.
            if (!$row && ($last!==null||!$terminal)) $this->insert($id,'installer',$title,$description,$route,$kind,'',false,true,$state);
            $row=$this->row($id);
        }
        // Deletion deliberately removes the row but retains the source cursor.
        // Neither a poll nor completion of a cleared job can recreate it.
        if (!$row) return $id;
        if ($row['revision']!==$state||$row['description']!==$description) {
            $delivery=$terminal&&$row['kind']==='loading'?'pending':$row['delivery'];
            $this->execute('UPDATE notices SET title=?,description=?,route=?,kind=?,revision=?,updated=?,unread=1,delivery=? WHERE id=?',
                [$title,$description,$route,$kind,$state,time(),$delivery,$id]);
        }
        return $id;
    }
    public function observeJob(?array $job, string $client = ''): ?array
    {
        return $this->atomic(function () use ($job,$client) {
            $id=$this->observeJobInner($job);
            if ($id===null) return null;
            $row=$this->row($id); $show=false;
            if ($client!=='' && !$this->isClosed($client) && $row && !in_array($row['delivery'],['push','history'],true)) {
                $owner=$row['owner'];
                // A live initiating/owning tab keeps the installer toast.
                // Only one tab can claim an unowned running or pending job.
                if ($owner===$client || (!$this->present($owner)&&($row['kind']==='loading'||$row['delivery']==='pending'))) {
                    $show=true;
                    $delivery=$row['kind']==='loading'?'pending':'toast';
                    $this->execute('UPDATE notices SET owner=?,delivery=? WHERE id=?',[$client,$delivery,$id]);
                }
            }
            $this->prune();
            return ['id'=>substr($id,4),'show'=>$show];
        });
    }

    // Poll only the fixed local Mailpit listing. Its Created field is the
    // receipt time, not the untrusted message Date header. The cursor and IDs
    // are separate from history, so clearing history cannot replay old mail.
    public function observeMail(array $messages): void
    {
        $this->atomic(function () use ($messages) {
            $stored=$this->meta('mail_cursor');
            $cursor=$stored===null?time():(int)$stored;
            $next=$cursor; $new=[];
            foreach (array_slice($messages,0,200) as $m) {
                if (!is_array($m)||!is_string($m['ID']??null)||!preg_match('~^[A-Za-z0-9]{22}$~D',$m['ID'])) continue;
                $stamp=is_string($m['Created']??null)?strtotime($m['Created']):false;
                if ($stamp===false||$stamp<0||$stamp>time()+60||$stamp<$cursor-3600) continue;
                $next=max($next,$stamp);
                $id=$m['ID'];
                $q=$this->execute('INSERT OR IGNORE INTO mail_seen(id,stamp) VALUES(?,?)',[$id,$stamp]);
                if ($stored!==null&&$stamp>=$cursor&&$q->rowCount()===1) $new[]=$m;
            }
            $this->setMeta('mail_cursor',(string)$next);
            $this->execute('DELETE FROM mail_seen WHERE stamp<?',[$next-3600]);
            $this->db->exec('DELETE FROM mail_seen WHERE id IN (SELECT id FROM mail_seen ORDER BY stamp DESC LIMIT -1 OFFSET 20000)');
            if (count($new)===1) {
                $m=$new[0]; $id=$m['ID'];
                $this->insert('mail-'.$id,'mail','Nowa wiadomość e-mail',
                    self::clean($m['Subject']??'(bez tematu)',180),'/#/mail/'.$id,'info');
            } elseif (count($new)>1) {
                $this->insert('batch-'.bin2hex(random_bytes(16)),'mail','Nowe wiadomości e-mail',
                    count($new).' nowych wiadomości w Mailpit.','/#/mail','info');
            }
            $this->prune();
        });
    }

    private function insertResult(string $id, int $stamp, string $category, string $title,
        string $description, string $route, string $kind, string $revision = ''): bool
    {
        // Reuse the existing receipt tombstones for all terminal outcomes.
        // The tombstone and the notice commit in the same SQLite transaction.
        if ($this->execute('INSERT OR IGNORE INTO service_results_seen(id,stamp) VALUES(?,?)', [$id,$stamp])->rowCount() !== 1) {
            return false;
        }
        $this->insert($id,$category,$title,$description,$route,$kind,'',false,true,$revision);
        $this->execute('UPDATE notices SET created=?,updated=? WHERE id=?', [$stamp,$stamp,$id]);
        return true;
    }

    private function pruneResults(int $now): void
    {
        $this->execute('DELETE FROM service_results_seen WHERE stamp<?', [$now-31*86400]);
        $this->db->exec('DELETE FROM service_results_seen WHERE id IN
            (SELECT id FROM service_results_seen ORDER BY stamp DESC,id DESC LIMIT -1 OFFSET 20000)');
    }

    // The notification only routes to the project. Its opaque journal ID is
    // neither the current revision nor an authorization to write.
    public function observeGitHubRequests(array $requests): void
    {
        if (!array_is_list($requests)) return;
        $this->atomic(function () use ($requests) {
            $now = time();
            $active = [];
            foreach (array_slice($requests, 0, self::LIMIT) as $request) {
                if (!is_array($request)) continue;
                $id = $request['id'] ?? null;
                $slug = self::project($request['slug'] ?? null);
                $stamp = $request['stamp'] ?? null;
                if (!is_string($id) || !preg_match('~^op-[a-f0-9]{32}$~D', $id) ||
                    $slug === '' || !is_int($stamp) || $stamp < $now-3600 || $stamp > $now+5) continue;
                $active[$id] = true;
                $this->insertResult($id, $stamp, 'project', 'GitHub · prośba o zgodę na zapis',
                    'Otwórz projekt i sprawdź zakres w sekcji GitHub.', '/#/project/'.$slug, 'info', 'github-request');
            }
            // A decision, expiry or Stop can precede the next delivery cycle.
            foreach ($this->execute("SELECT id FROM notices WHERE revision='github-request' AND delivery='pending'")->fetchAll() as $row) {
                if (!isset($active[$row['id']])) {
                    $this->execute("UPDATE notices SET delivery='history' WHERE id=?", [$row['id']]);
                }
            }
            $this->pruneResults($now);
            $this->prune();
        });
    }

    // A refused start is a terminal observation. Keep only the opaque receipt
    // and fixed guidance, even when the source task later changes or disappears.
    public function observeNativeStartRefusals(array $refusals): void
    {
        if (!$refusals || count($refusals)>32 || !array_is_list($refusals)) return;
        $this->atomic(function () use ($refusals) {
            $now = time();
            foreach ($refusals as $refusal) {
                if (!is_array($refusal) || count($refusal)!==2) continue;
                $id = $refusal['id'] ?? null;
                $stamp = $refusal['stamp'] ?? null;
                if (!is_string($id) || !preg_match('~^op-[a-f0-9]{32}$~D', $id) ||
                    !is_int($stamp) || $stamp < $now-3600 || $stamp > $now) continue;
                $this->insertResult($id, $stamp, 'project', 'Paperclip · sprawdź przydział projektu',
                    'Zatrzymano start zadania. Nie wybrano projektu lub brakuje aktywnego przydziału. Sprawdź dostęp w DevStack. Chat działa bez projektu.',
                    '/#/extensions/local-ai', 'error', 'native-start-refusal');
            }
            $this->pruneResults($now);
            $this->prune();
        });
    }

    public function observeInstructionResults(array $results): void
    {
        $this->atomic(function () use ($results) {
            $now = time();
            $labels = [
                'done'=>'Gotowe', 'manual'=>'Pozostały dowiązania ręczne', 'conflict'=>'Konflikty',
                'error'=>'Błędy', 'inactive'=>'Zarządzanie pozostaje wyłączone',
                'unchanged'=>'Ustawienie lub migracja bez zmian', 'superseded'=>'Zastąpione nowszym zleceniem',
                'removed'=>'Usunięte projekty', 'unavailable'=>'Wydanie niedostępne lub zmienione',
                'expired'=>'Przekroczony czas oczekiwania',
            ];
            foreach (array_slice($results, 0, 64) as $result) {
                if (!is_array($result)) continue;
                $key = self::client($result['id'] ?? null);
                $extension = $result['extension'] ?? null;
                $slug = $result['slug'] ?? null;
                $action = $result['action'] ?? null;
                $enabled = $result['enabled'] ?? null;
                $counts = $result['outcomes'] ?? null;
                $stamp = $result['stamp'] ?? null;
                if ($key === '' || !is_string($extension) || !preg_match('~^[a-z][a-z0-9-]{0,39}$~D',$extension) ||
                    !is_string($slug) || ($slug !== '' && self::project($slug) === '') ||
                    !in_array($action,['sync','set_automatic','migrate'],true) ||
                    ($action === 'set_automatic' ? !is_bool($enabled) : $enabled !== null) ||
                    ($action === 'migrate' && $slug === '') ||
                    !is_array($counts) || array_diff_key($counts,$labels) ||
                    array_filter($counts,static fn($count) => !is_int($count) || $count < 1 || $count > 1000000) ||
                    ($slug !== '' && array_sum($counts) !== 1) ||
                    !is_int($stamp) || $stamp < $now-30*86400 || $stamp > $now+5) continue;
                $route = '/#/extensions/' . $extension;
                if ($slug !== '') $route = isset($counts['removed']) ? '/#/projects' : '/#/project/' . $slug;
                $description = $slug !== '' ? (self::clean($result['name'] ?? '',70) ?: $slug) : '';
                $details = [];
                foreach ($labels as $outcome => $label) {
                    if (isset($counts[$outcome]) && $outcome !== 'done') {
                        $details[] = $slug === '' ? $label . ' ' . $counts[$outcome] : $label;
                    }
                }
                if ($slug === '' && isset($counts['done'])) array_unshift($details,'Gotowe ' . $counts['done']);
                if ($details) $description .= ($description !== '' ? ' · ' : '') . implode(' · ', $details);

                $kind = 'info';
                if (array_intersect_key($counts, array_flip(['error','conflict','unavailable','expired']))) {
                    $kind = 'error';
                    $title = array_keys($counts) === ['conflict']
                        ? 'Konflikt synchronizacji instrukcji' : 'Synchronizacja instrukcji zakończona z problemami';
                } elseif ($counts === []) {
                    $title = 'Brak projektów do synchronizacji';
                } elseif (isset($counts['manual'])) {
                    $title = 'Synchronizacja zakończona z ręcznymi dowiązaniami';
                } elseif (isset($counts['removed']) || isset($counts['superseded'])) {
                    $title = 'Zakończono obsługę zlecenia synchronizacji';
                } elseif (isset($counts['inactive']) || isset($counts['unchanged'])) {
                    $title = 'Sprawdzono konfigurację instrukcji';
                } else {
                    $kind = 'success';
                    $title = match ($action) {
                        'set_automatic' => $enabled ? 'Automatyczne instrukcje włączone' : 'Automatyczne instrukcje wyłączone',
                        'migrate' => 'Migracja instrukcji zakończona',
                        default => 'Synchronizacja instrukcji zakończona',
                    };
                }
                $this->insertResult('op-'.$key,$stamp,'project',$title,$description,$route,$kind,'instruction:'.$key);
            }
            $this->pruneResults($now);
            $this->prune();
        });
    }

    public function observeServices(array $services, array $results = []): void
    {
        $this->atomic(function () use ($services,$results) {
            // A completed systemctl action has its own stable identity and
            // survives panel disconnection. The daemon keeps a bounded
            // receipt journal; a deleted history item must never be replayed.
            $now=time();
            $completed=[];
            foreach (array_slice($results,0,200) as $result) {
                if (!is_array($result)) continue;
                $key=$result['id']??null; $service=$result['service']??null;
                $action=$result['action']??null; $outcome=$result['outcome']??null;
                $state=$result['state']??null; $stamp=$result['stamp']??null;
                if (!is_string($key)||!preg_match('~^[a-f0-9]{32}$~D',$key)||
                    !is_string($service)||!preg_match('~^[a-z][a-z0-9-]{0,31}$~D',$service)||
                    !in_array($action,['start','stop','restart'],true)||
                    !in_array($outcome,['success','error'],true)||
                    !in_array($state,['active','inactive','failed','activating','deactivating','reloading','refreshing','unknown'],true)||
                    !is_int($stamp)||$stamp<$now-30*86400||$stamp>$now+5) continue;
                $id='service-'.$key;
                // Defense in depth: even a malformed success receipt cannot
                // present a stopped service as a successful start/restart.
                $success=$outcome==='success'&&$state===($action==='stop'?'inactive':'active');
                $title=$success?['start'=>'Usługa uruchomiona','restart'=>'Usługa uruchomiona ponownie','stop'=>'Usługa zatrzymana'][$action]:
                    'Nie potwierdzono wykonania polecenia usługi';
                $description=self::clean($result['name']??$service,60).' — '.['start'=>'uruchomienie','restart'=>'restart','stop'=>'zatrzymanie'][$action];
                if ($this->insertResult($id,$stamp,'service',$title,$description,'/#/dashboard',$success?'success':'error') &&
                    $stamp >= $now-120) $completed[$service] = $state;
            }
            $this->pruneResults($now);
            $previous=json_decode($this->meta('service_states','{}'),true);
            $next=[];
            foreach (array_slice($services,0,24) as $service) {
                $id=$service['id']??null; $state=$service['state']??null;
                if (!is_string($id)||!preg_match('~^[a-z][a-z0-9-]{0,31}$~D',$id)||!is_string($state)) continue;
                $next[$id]=$state;
                // The same observed failure/recovery was already described
                // by a new terminal receipt. Spontaneous transitions remain.
                if (($completed[$id]??null)===$state) continue;
                if (isset($previous[$id])&&$previous[$id]!==$state&&$state==='failed') {
                    $this->insert('service-'.bin2hex(random_bytes(16)),'service','Awaria usługi',
                        self::clean($service['name']??$id,60),'/#/dashboard','error');
                }
                if (isset($previous[$id])&&$previous[$id]==='failed'&&$state==='active') {
                    $this->insert('service-'.bin2hex(random_bytes(16)),'service','Usługa ponownie aktywna',
                        self::clean($service['name']??$id,60),'/#/dashboard','success');
                }
            }
            $this->setMeta('service_states',json_encode($next,JSON_THROW_ON_ERROR));
            $this->prune();
        });
    }
    public function acknowledge(string $id, string $client): void
    {
        $id=self::validId($id);
        if ($client!=='') $this->execute("UPDATE notices SET delivery='toast' WHERE id=? AND owner=? AND direct=1 AND delivery='pending'",[$id,$client]);
    }

    public function poll(string $client, bool $claim = true, mixed $opened = null, mixed $retired = []): array
    {
        // Only bounded, explicitly retired lifetimes may be replayed by a
        // restored/reloaded document. A duplicate tab never retires a live ID.
        if (!is_array($retired)||!array_is_list($retired)||count($retired)>16) {
            throw new InvalidArgumentException('Nieprawidłowa lista zamkniętych klientów.');
        }
        foreach ($retired as $old) {
            if (self::client($old)===''||$old===$client) {
                throw new InvalidArgumentException('Nieprawidłowy zamknięty klient.');
            }
        }
        return $this->atomic(function () use ($client,$claim,$opened,$retired) {
            $this->prune();
            $present=$this->touch($client);
            if ($present) foreach (array_unique($retired) as $old) $this->closeClient($old);
            if ($opened!==null) {
                // The clicked journal event alone is read before collecting
                // toasts and returning the authoritative history snapshot.
                // A stale click after deletion is a no-op, not an insert.
                $id=self::validId($opened);
                $this->execute("UPDATE notices SET unread=0,
                    delivery=CASE WHEN delivery='pending' AND kind!='loading' THEN 'history' ELSE delivery END
                    WHERE id=?",[$id]);
            }
            $deliver=[];
            if ($present&&$claim) {
                $rows=$this->execute("SELECT * FROM notices WHERE delivery='pending' AND kind!='loading' AND id NOT LIKE 'job-%' ORDER BY created,id LIMIT 40")->fetchAll();
                foreach ($rows as $row) {
                    if (count($deliver)>=3) break;
                    // The initiating tab already has the operation toast; wait
                    // for its explicit acknowledgement. Other tabs do not repeat it.
                    if ($row['direct'] && ($row['owner']===$client||$this->present($row['owner'])||$row['created']>time()-3)) continue;
                    $this->execute("UPDATE notices SET delivery='toast',owner=? WHERE id=?",[$client,$row['id']]);
                    $deliver[]=self::publicRow($row);
                }
            }
            return ['items'=>array_map(self::publicRow(...),$this->execute('SELECT * FROM notices ORDER BY updated DESC,id DESC LIMIT '.self::LIMIT)->fetchAll()),
                'toast'=>$deliver,'push_categories'=>$this->categories(),'windows_enabled'=>devstack_windows_notification_since()!==null,'subscribed'=>false];
        });
    }
    public function mutate(string $action, mixed $id = null): void
    {
        $this->atomic(function () use ($action,$id) {
            if ($action==='clear') {
                $this->execute("INSERT OR IGNORE INTO job_tombstones SELECT id,? FROM notices WHERE id LIKE 'job-%'",[time()]);
                $this->db->exec('DELETE FROM notices');
            }
            elseif ($action==='read-all') $this->db->exec('UPDATE notices SET unread=0');
            elseif ($action==='delete') {
                $id=self::validId($id);
                if (str_starts_with($id,'job-')) $this->execute('INSERT OR IGNORE INTO job_tombstones SELECT id,? FROM notices WHERE id=?',[time(),$id]);
                $this->execute('DELETE FROM notices WHERE id=?',[$id]);
            }
            elseif ($action==='read') $this->execute('UPDATE notices SET unread=0 WHERE id=?',[self::validId($id)]);
            else throw new InvalidArgumentException('Nieznana operacja powiadomienia.');
        });
    }

    public function categories(): array
    {
        $value=json_decode($this->meta('push_categories','["mail","project","installer","service"]'),true);
        return is_array($value)?array_values(array_intersect(self::CATEGORIES,$value)):[];
    }
    public function setCategories(mixed $value): void
    {
        if (!is_array($value)||!array_is_list($value)||count($value)>count(self::CATEGORIES)||
            array_filter($value,static fn($v)=>!is_string($v)||!in_array($v,self::CATEGORIES,true))) {
            throw new InvalidArgumentException('Nieprawidłowe kategorie powiadomień.');
        }
        $this->setMeta('push_categories',json_encode(array_values(array_unique($value)),JSON_THROW_ON_ERROR));
    }
    // Legacy endpoint cleanup remains idempotent; no new subscription can be created.
    public function unsubscribe(): void
    {
        if ($this->meta('subscription')!==null) $this->execute("DELETE FROM metadata WHERE key='subscription'");
    }

    /** Reserve only local WinRT delivery; keep the historic journal field names. */
    public function claimPush(?int $windowsEnabledSince = null): ?array
    {
        return $this->atomic(function () use ($windowsEnabledSince) {
            $this->prune();
            // Retire only the obsolete subscription record, even with a live
            // panel or without opt-in. Never clear categories or history.
            $this->unsubscribe();
            if ($windowsEnabledSince===null || $this->anyPresent()) return null;
            // Mail, approval requests and start refusals have no operation toast to
            // acknowledge. Once no client is present, dispatch in the same
            // collector cycle instead of waiting for the next timer tick.
            // Keep the existing grace period for all other events.
            foreach ($this->execute("SELECT * FROM notices WHERE delivery='pending' AND kind!='loading' AND push=1
                AND updated>=? AND (((category='mail' OR revision IN ('github-request','native-start-refusal')) AND direct=0) OR updated<=?) ORDER BY updated,id LIMIT 200",
                [$windowsEnabledSince,time()-2])->fetchAll() as $row) {
                if (!in_array($row['category'],$this->categories(),true)) continue;
                // Claim once before the network call. Unknown delivery is not
                // retried (avoid duplicate system notifications).
                $this->execute("UPDATE notices SET delivery='push' WHERE id=?",[$row['id']]);
                return ['id'=>$row['id'],'journal_age_s'=>max(0,time()-(int)$row['updated']),
                    'subscription'=>null,
                    // Generic text only. No subject, recipient, hostname,
                    // project name, secret or original daemon output in push.
                    'payload'=>['id'=>$row['id'],'category'=>$row['category'],'kind'=>$row['kind']]];
            }
            return null;
        });
    }
    public function pushFailed(string $id, bool $expired): void
    {
        $this->atomic(function () use ($id,$expired) {
            $this->execute("UPDATE notices SET delivery='history' WHERE id=? AND delivery='push'",[$id]);
            if ($expired) $this->unsubscribe();
        });
    }
}

function devstack_notice_operation(string $path, array $body, array $result, bool $ok = true): array
{
    try {
        $store=new DevStackNotices();
        $id=$store->operation($path,$body,$result,DevStackNotices::client($_SERVER['HTTP_X_DEVSTACK_CLIENT']??null),$ok);
        if ($id!==null) $result['notification_id']=$id;
    } catch (Throwable) {
        // A notification failure must NEVER turn a completed mutation into an
        // apparent failed operation that invites a dangerous retry.
        error_log('DevStack notification journal unavailable.');
    }
    return $result;
}

/** Complete authenticated API operations at one response boundary.
 * Only real execution failures are journaled; authentication and request
 * validation responses remain transient. Installer failures may already
 * have a stable job record and are observed by that existing lifecycle.
 */
function devstack_operation_response(string $path, array $body, int $status, array $value, bool $executionFailed = false): array
{
    if (DevStackNotices::postPolicy($path)!=='journal') return $value;
    if ($status>=200 && $status<300 && ($value['ok']??false)===true) {
        $result=$value['result']??null;
        $recorded=devstack_notice_operation($path,$body,is_array($result)?$result:[]);
        if (is_array($result)) $value['result']=$recorded;
        elseif (isset($recorded['notification_id'])) $value['notification_id']=$recorded['notification_id'];
    } elseif ($executionFailed && !DevStackNotices::installerOperation($path,$body)) {
        $value += devstack_notice_operation($path,$body,[],false);
    }
    return $value;
}
