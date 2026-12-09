# Zintegrowana próba RO właściciela SDK

Użyj istniejącego joba Ubuntu 26.04 i jego instalatora, Core, CA, PostgreSQL,
Node 24, pnpm 9.15.4, Rust 1.97.1 i przypiętego stockowego Codexa.
W tej próbie job buduje Runnera i wtyczkę z tego samego checkoutu
Paperclip co SDK. Pliki buildu pozostają na maszynie joba.

W istniejącym kroku przygotowania zachowaj oddzielne źródła fixture i produktu.

1. Zarchiwizuj dotychczasowe pliki fixture z dokładnego tematu testowego.
   Do listy archiwizowanych ścieżek dodaj
   `tests/native-runner-installed/paperclip-sdk-owner-ro.patch`.
2. Do świeżej instalacji ustaw payload na opublikowane #168
   `35c4804e7a1adc8cda7532b0752a83324c49b2c4`, drzewo
   `4483192782870d8e14f37845fe05c4b4fd53ae9d`.
   Ten payload i temat fixture mają osobne historie. Dla RO pobierz dokładny
   commit z tego samego repozytorium i sprawdź jego SHA i drzewo przed
   odłączeniem HEAD. Dla trybu Developer zachowaj dotychczasową kontrolę
   przodka.
3. Po sprawdzeniu oficjalnego tagu Paperclip `v2026.1207.0` i HEAD
   `89c6e38ad182962d6deb99f58580b822131316f2` nałóż dotychczasowy
   `paperclip-sdk-owner.patch`. Po potwierdzeniu drzewa pośredniego
   `2e3829cb1d6f4dc8400d7918282534794bc2fafe` zastosuj tylko w RO:

   ```bash
   ro_patch="$SDK_OWNER_ASSETS/tests/native-runner-installed/paperclip-sdk-owner-ro.patch"
   printf '%s  %s\n' 851bc515664b2f72bd4e55d5724aa0eb1cf4667cd2e5815915333a8e25938491 "$ro_patch" | sha256sum --check
   git -C "$pc" apply --index --unidiff-zero "$ro_patch"
   test "$(git -C "$pc" write-tree)" = 8dfd83c4568442a2e6e9961c35c28867a8949945
   ```

Ustaw `SDK_OWNER_SMOKE_MODE=read-only` przed dotychczasowym wywołaniem
`installed-ci.sh`. Zachowaj istniejące `PAPERCLIP_NATIVE_CHECKOUT`,
`SDK_OWNER_RUNNER` i `SDK_OWNER_SMOKE`. Skrypt używa dotychczasowego
builda z lockfile i instalacji fixture. Wiąże wynikowy SHA-256 Runnera
z konfiguracją właściciela oraz zgłoszeniem tej samej dzierżawy.
Po rozliczeniu sprawdza ponownie zainstalowane binarium i tryb 0755.

Zakres próby to cap i grant RO bez usług, `acquire → prepare → submit`,
uwierzytelnione PRP WSS, dokładny Stop, zwrot fikcyjnego snapshotu i
zwolnienie tej samej dzierżawy w PostgreSQL. Zachowuje diagnostykę etapów
#167. Odczyt w rzeczywistej dzierżawie należy do osobnego pilota.
