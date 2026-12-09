# Instalacyjny smoke właściciela SDK

Nałóż ten diff bez stagingu na DevStack po poprawkach z review.
Indeks zainstalowanego kandydata ma zachować drzewo
`28d7adea4630a714bfe5b7f077ccda73fc0f8cc6`. Użyj osobnej kopii
Paperclip z HEAD `89c6e38ad182962d6deb99f58580b822131316f2` i drzewem
`2e3829cb1d6f4dc8400d7918282534794bc2fafe` w indeksie. Skrypt przyjmuje
poprawiony plik `devstack-native-installed-smoke-release-check.ts`
i sprawdza jego SHA-256 przed instalacją pod kanoniczną nazwą.

Na świeżym Ubuntu 26.04 z systemd użyj tego samego etapu instalacji
DevStack, Node 24, Codex 0.170.0 i backportu Bubblewrap 0.13.1 co #166.
Wymagane są pnpm 9.15.4, Rust 1.97.1 i binaria lokalnego serwera PostgreSQL
w katalogu zgłaszanym przez `pg_config --bindir`. Checkout Paperclip ma
być czytelny dla osobnego konta Core. Zainstalowany vhost musi udostępniać
TLS wyłącznie na loopback przy użyciu istniejącego CA DevStack.
Uruchom z katalogu repozytorium DevStack jako użytkownik joba.

```bash
bash tests/native-runner-installed/run-sdk-owner.sh --preflight "$PAPERCLIP_CHECKOUT" "$SMOKE_TS"
bash tests/native-runner-installed/run-sdk-owner.sh "$PAPERCLIP_CHECKOUT" "$SMOKE_TS"
```

Harness buduje przypięte zależności Core/SDK i Runnera, zakłada jeden
prosty projekt przez funkcje instalacyjnej fixture #166, rejestruje
grant i ogranicza próby do jednego syntetycznego agenta. Uruchamia
własny Postgres na 127.0.0.1:55438 oraz jedną usługę Core z uwierzytelnieniem
MainPID. Wykorzystuje istniejącą trasę loopback PRP na 127.0.0.1:43127.
Test nie otwiera sesji modelu. Używa wyłącznie fikcyjnej subskrypcji.
Trusted Runner i App Server pozostają w swoim normalnym kontekście
sieciowym. Executor zachowuje istniejącą izolację i nie dostaje poświadczeń.

PASS wymaga nabycia lease, jednorazowego wykorzystania autoryzacji,
uwierzytelnionego PRP WSS, dokładnego Stop, zwrotu syntetycznego
poświadczenia i zakończenia przekazania. Wynik `releaseRunLeases()`
musi zawierać identyfikator tej dzierżawy, a ten sam rekord w PostgreSQL
musi mieć status `released`.

Pułapka EXIT sprząta usługę i socket, grant, projekt, konta, lokalny
Postgres i konfigurację fixture. Przywraca vhost i usuwa wyłącznie
dopisany wiersz hosts. W razie niepotwierdzonego rozliczenia zachowuje
prywatny stan właściciela do sprawdzenia i zgłasza błąd. Zależności
zbudowane w jednorazowej kopii Paperclip pozostają w niej do końca joba.
