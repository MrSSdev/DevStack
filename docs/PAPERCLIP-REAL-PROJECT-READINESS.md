# DevStack × Paperclip — od pilota do rzeczywistych projektów

**Niezależny przegląd architektury i propozycja planu wykonawczego, 12.12.2026.**

Status: **propozycja do uzgodnienia, nie implementacja ani dodatkowy odbiór**. Bazą przeglądu jest Core `84977f42da8d488808d3ea6d9c83a01c07f2f715`, przypięty upstream Paperclip `89c6e38ad182962d6deb99f58580b822131316f2` oraz oddzielny kandydat domen #180 `9719ea110f1512c7574d9f80d9fe9db8979ddef5`. Stan instalacji fizycznej przyjmujemy z raportów odbioru, nie z nowego odczytu ASUS-a. Nie uruchomiono tutaj nowych prób modelu ani WSL. Przed implementacją należy ponownie sprawdzić aktualny SHA i ewentualne nowsze prace.

Powiązane: #100 (Codex), #106 (Qwen), #101 (Paperclip/Dot), #150 i #180 (domeny), #61 (status wersji), #184 (Svelte). Obowiązująca [strategia właściciela](https://github.com/MrSSdev/AsusDevDoc/blob/3473ea4625f480cee91e9ffa53b52e8f61e1e59f/ASUS/DEVSTACK-PAPERCLIP-STRATEGIA-2026-12-05.md#1-docelowy-podział-odpowiedzialności), zwłaszcza sekcje 8, 11–13.

## 0. Cel i niezmienne założenia

Celem nie jest następny specjalny pilot, lecz normalne środowisko pracy: właściciel wybiera istniejący projekt, przyznaje Paperclipowi jeden maksymalny profil, a następnie zleca rzeczywiste prace bez powtarzania zgód, konfiguracji i logowania dla każdego zadania.

| Element | Docelowa odpowiedzialność |
|---|---|
| Paperclip | Zadania, agent, kolejka, priorytet, harmonogram, budżet pracy, model, obsługa wyniku i cyklu życia zadania. |
| DevStack | Mapowanie zatwierdzonego projektu, maksymalny profil oraz dozwolone usługi, izolacja systemowa, identyfikacja i nadzór nad rzeczywistymi procesami, Stop/revoke/recovery. |
| Runner / wykonawca | Wykonanie jednej autoryzowanej sesji i przekazanie wiarygodnego stanu; nie jest źródłem własnych uprawnień. |
| Właściciel | Raz nadaje lub zmienia przydział w DevStack, ustala zadania i skład zespołu w Paperclip. Nie zatwierdza każdego zwykłego uruchomienia. |

Zachować jeden przydział Paperclip × projekt, domyślnie Brak dostępu, RO lub Programista. Paperclip może zawęzić rolę, ale nie może przekroczyć przydziału. Agent, zadanie i uruchomienie są identyfikatorami wykonania, nie osobnymi ręcznymi zgodami. Nie obiecywać systemowego RO recenzenta na podstawie samej nazwy roli w Paperclip przy wspólnym RW.

Nie tworzyć drugiego systemu kolejek, budżetów biznesowych, katalogu agentów ani menedżera logowania w DevStack. Nie przyznawać Paperclipowi lub agentom ogólnych uprawnień administracyjnych, bezpośredniego dostępu do hosta czy pozostałych projektów. Nie otwierać sieci, nie udostępniać poświadczeń projektom ani nie włączać płatnego API jako fallbacku. Osobisty ChatGPT/Codex właściciela pozostaje niezależny.

**Zakończone odbiory:** RO na `32fdb98`, rzeczywista edycja MRS-15 na `57470da`, wyjaśnienie statusu dzierżawy #185, fizyczny reconnect #187 zgodnie z raportem. Zachować te dowody; nie powtarzać identycznych prób tylko dlatego, że zaczyna się nowy zakres. Nie traktować wcześniejszego odbioru E2 ani bezpośredniego Qwena jako dowodu pełnej natywnej integracji Paperclip.

## 1. P0 funkcjonalne: zakończyć zależność od dwóch nazw projektów testowych

### Co rzeczywiście jest w kodzie

- [paperclip_pc01.py: stałe i polityka](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_pc01.py#L24-L43), [load_policy](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_pc01.py#L113-L169): `CHECKOUTS` to dwa konkretne slugi fixture, a mapowanie polityki jest ograniczone do 1–2 wpisów. Jest też jedna tożsamość agenta.
- [paperclip_project_cap.require_project](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_project_cap.py#L229-L238) wymaga zarejestrowanego, izolowanego checkoutu **i** slugu z tej listy. Zatem sam wybór dowolnego zwykłego projektu z UI nie wystarczy do przydzielenia mu dostępu.
- [paperclip_project_cap.project_binding / snapshot / allows](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_project_cap.py#L171-L228): powiązanie uwzględnia m.in. stempel całego pliku polityki i pojedynczego agenta. Zmiana pliku polityki, także niezwiązana z konkretnym projektem, zmienia składnik identyfikatora; niezgodność oznacza profil none. To zachowanie potwierdza kod, nie nowa próba fizyczna.
- [PendingNativeStart.project_grant](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1351-L1390) już weryfikuje zarejestrowane powiązanie, rewizję cap i techniczny grant. [apply_cap](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_project_cap.py#L307-L363) zawiera transakcyjny mechanizm zamiaru zmiany i drain. To należy wykorzystać.

### Rekomendacja

Oddzielić produkcyjną politykę integracji od polityki syntetycznego PC-01. Zachować istniejące zabezpieczenia i ograniczenia fixture w ich zakresie. Produkcyjny przydział oprzeć na istniejącym rejestrze izolowanych projektów DevStack, chronionym mapowaniu rzeczywistego ID projektu Paperclip do niezmiennego ID lokalnego checkoutu oraz rewizji przydziału. Nie wybierać katalogu na podstawie ścieżki podanej przez agenta, nazwy w prompcie lub odpowiedzi modelu.

Użyć istniejącej warstwy cap/controller i mechanizmu drain, zamiast budować drugi rejestr uprawnień. Powiązanie produkcyjne powinno identyfikować konkretną instancję/organizację integracji i konkretną parę projektów; zmiana mapowania A ma unieważnić stare A, a nie przypadkowo odebrać B tylko dlatego, że zmienił się wspólny plik. Zmiana tożsamości zaufanej instancji nadal może wymagać ponownego potwierdzenia wszystkich dotyczących jej przydziałów. Migrację starych powiązań zaprojektować jawnie: żadnego automatycznego rozszerzania pilota na nowe projekty.

Wybór agenta pozostaje w Paperclip. Tożsamość agenta i typu wykonawcy musi pochodzić ze zweryfikowanego cyklu życia tej instancji, a nie z samodzielnej deklaracji procesu w checkoutcie. Nie usuwać kontroli pojedynczego agenta bez zastąpienia jej sprawdzonym kontraktem dopuszczania wykonawców.

### Odbiór

- [ ] Dwa **zwykłe zarejestrowane projekty o innych nazwach niż PC-01**, z odrębnymi mapowaniami, oraz projekt bez przydziału; dodatkowy wpis poza historycznym limitem dwóch nie wymaga specjalnej nazwy.
- [ ] Utworzenie/usunięcie/zmiana mapowania A nie przyznaje nowych praw i nie unieważnia niezwiązanego B; zmiana A blokuje stare uruchomienia i potwierdza ich zakończenie przed nowym przydziałem.
- [ ] Dwa zwykłe kolejne zadania na tym samym przydziale kończą się bez zmiany profilu przez właściciela. Stop pierwszego zadania nie jest revoke projektu. Cofnięcie przydziału blokuje kolejne starty, również stare żądania z kolejki.
- [ ] Nieaktualne mapowanie, zmieniony checkout, nieznana instancja lub wykonawca, nieizolowany projekt i niepotwierdzony stan nie dają dostępu. Zachować brak fallbacku i istniejące testy granicy projektu.
- [ ] Udokumentowana migracja stanu pilota; brak dodatkowej usługi i brak ręcznego edytowania konfiguracji dla każdego nowego projektu.

## 2. P0 funkcjonalne: cykl życia zadania zamiast sztywnego czasu pilota (#100)

### Rozróżnienie czterech mechanizmów

| Mechanizm | Obecne / docelowe znaczenie |
|---|---|
| Przydział projektu | Trwała decyzja właściciela (profil i usługi), aż do jawnej zmiany/revoke. Nie jest odnawiana przez heartbeat. |
| Dzierżawa środowiska zadania | Techniczne powiązanie wykonawcy z autoryzowanym przebiegiem. Jej koniec musi prowadzić do rzeczywistego zakończenia i rozliczenia zasobów. |
| Dzierżawa połączenia PRP | Paperclip uwierzytelnia i odnawia własny kanał Runnera. To nie jest automatyczne odnowienie przydziału ani lokalnej dzierżawy wykonania. |
| Krótkie terminy operacyjne | Start, handoff, RPC, potwierdzenie sprzątania itp. Służą ograniczeniu niepewnych operacji. Nie są budżetem całej pracy agenta. |

### Źródła i ograniczenie

- [Allocation](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_owner.py#L187-L233) nakłada własny limit 120 s także na dłuższe żądanie.
- [worker_seconds](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_pc01.py#L35-L62) ma osobne 120 s dla native-exec; [exec_server](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1434-L1475) bierze minimum tego czasu i terminu dzierżawy. [enqueue](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L604-L639) ustawia systemowy limit czasu na podstawie pozostałego budżetu; [launch_native_runner](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1565-L1617) i [launch_runner](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_exec.py#L254-L330) przekazują budżet do Runnera. Samo zmienienie jednej stałej nie wystarczy. Naprawiony wcześniej limit 25 s nie jest tym samym problemem.
- [Paperclip — providerAttestedLeaseExpiry](https://github.com/paperclipai/paperclip/blob/89c6e38ad182962d6deb99f58580b822131316f2/server/src/services/environment-runtime.ts#L3374-L3415): Core odróżnia żądany termin od terminu potwierdzonego przez providera; wartość w bazie bez faktycznego egzekwowania nie zastępuje ważności zasobu.
- [Paperclip — PRP renewal](https://github.com/paperclipai/paperclip/blob/89c6e38ad182962d6deb99f58580b822131316f2/packages/paperclip-runner/src/control-plane/durable-prp-control-plane.ts#L3579-L3640) obsługuje odnowienie połączenia. [Nasza nakładka](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/integrations/paperclip/native-readiness.patch#L1734-L1752) przekazuje żądany termin do ownera i weryfikuje odpowiedź. Na przejrzanej ścieżce nie stwierdzono operacji odnawiania lokalnej alokacji podczas pracy. Nie zakładać, że upstreamowy renewal/budget.increase zmienia już wszystkie pozostałe terminy.
- [Owner serve](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_owner.py#L925-L1002) ma obsługę stop/complete/retire i sprzątanie przy utracie kanału. [settle_paperclip / return_to_grant](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1757-L1813) oraz [return_to_grant](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1948-L1990) już odróżniają rozliczenie uruchomienia od trwałego przydziału.

### Decyzja architektoniczna do realizacji

**Nie ustanawiać drugiego niezależnego limitu pracy ani drugiej procedury odnawiania tylko dlatego, że DevStack jest odrębnym komponentem.** Paperclip jest źródłem cyklu życia zadania. DevStack jest źródłem uprawnień do projektu i egzekwuje aktualny cykl życia wobec swoich procesów.

Przykład:

    Właściciel: Sklep / Paperclip / Programista (trwały przydział)
                                  |
    Paperclip: start zadania A -> zaufana autoryzacja przebiegu
                                  |
    DevStack: sprawdzenie przydziału -> izolowana sesja A
                                  |
    Paperclip: A nadal aktywne -> istniejący nadzór Runnera
    DevStack: ten sam zakres i ta sama sesja, bez nowej zgody
                                  |
    Paperclip: done lub cancel -> zakończenie A
    DevStack: zatrzymanie/sprzątanie A; przydział pozostaje
                                  |
    Paperclip: kolejne zadanie B -> odrębna sesja B
    Właściciel: revoke -> blokada kolejnych startów + drain projektu

Jeżeli właściciel nie ustalił osobnego budżetu, zadanie nie powinno być przerywane przez arbitralny krótki czas wybrany dla PC-01. Nadal obowiązują rzeczywiste budżety Paperclip, ograniczenia zasobów systemowych i bezpieczne zakończenie po utracie nadzoru. Nie oznacza to nieograniczonego działania bez kontrolera.

**Kolejność techniczna:**

1. Ustalić na dokładnej przypiętej wersji publiczny kontrakt providera/Runnera dotyczący czasu życia, dopuszczalnej wartości braku terminu, zakończenia, anulowania, utraty PRP i ewentualnej zmiany budżetu. Zestawić realne źródła limitu Paperclip i dowody, że Stop dociera do izolowanego wykonawcy. Nie traktować istnienia komunikatu PRP renewal jako dowodu przedłużenia środowiska.
2. Preferować istniejący wspierany cykl życia `per_turn` i budżet zadania Paperclip oraz powiązanie lokalnego wykonawcy z tym cyklem. Ograniczenia ownera, markera, systemd i Runnera muszą odpowiadać tej samej zatwierdzonej polityce. Nie wydłużać pojedynczej warstwy poza faktycznie ważną autoryzację pozostałych. Zachować ograniczone terminy przyjęcia, handoff i sprzątania oraz ich zachowanie przy Stop.
3. Jeżeli wspierany kontrakt w przypiętej wersji umożliwia kontrolowane wykonanie do zdarzenia końcowego bez niezależnej granicy całego zadania, wykorzystać to. Jeżeli wymaga skończonego provider-attested terminu, najpierw wykorzystać istniejące ustawienia budżetu Paperclip, bez własnego arbitralnego skracania; potwierdzić, czy wspierana zmiana budżetu rzeczywiście obejmuje środowisko i wszystkie lokalne warstwy. Jeśli nie, oznaczyć ten limit jako ograniczenie kompatybilności i zaproponować najmniejszą zmianę wspieranego kontraktu. Nie symulować odnowienia przez przesuwanie zegara, zmianę samego rekordu lub ponawianie całego zadania.
4. Sprawdzić reakcję na utratę nadzoru, w tym zawieszony kontroler, nie tylko rozłączenie. Wykorzystać istniejące zdarzenia zakończenia, stan procesu, kontrolowany kanał i mechanizmy drain/recovery. **Dodatkowy lokalny watchdog rozważać wyłącznie dla udokumentowanej luki**, jako ochronę przed osieroceniem konkretnej sesji, nie drugi grant, kolejkę ani mechanizm ręcznego odnawiania zgody. Nie wymagać komunikatu o postępie od modelu; brak logów w czasie długiego testu nie jest sam w sobie awarią.
5. Zachować dzisiejszy ograniczony tryb tam, gdzie nowego kontraktu jeszcze nie potwierdzono. Usunąć zależność produkcyjnego trybu od stałych PC-01 dopiero po regresji całego cyklu życia. Nie osłabiać izolacji ani mechanizmu Stop w celu zaliczenia długiej próby.

**Zatrzymanie ma zawsze pierwszeństwo:** po anulowaniu, utracie przydziału lub zamknięciu generacji nie ma reaktywacji tej sesji przez spóźnione zdarzenie. Reconnect przywraca transport, nie powtarza operacji (#187). Nie uruchamiać modelu, aby testować sam transport.

### Odbiór

- [ ] Bez modelu: rzeczywisty natywny cykl życia z zadaniem dłuższym niż historyczne 120 s, a nie tylko zmieniona liczba lub atrapowy zegar. To samo uruchomienie i izolowany wykonawca, zwykła praca i poprawne zakończenie, bez dodatkowej zgody.
- [ ] Dłuższy test z okresami bez nowych logów nie jest mylnie przerywany, gdy kontrolowany przebieg jest zdrowy i ma ważny budżet.
- [ ] Stop i revoke w pracy oraz podczas startu; anulowanie w Paperclip i DevStack, wygaśnięcie faktycznego budżetu, utrata/zawieszenie nadzoru, restart/recovery, brak późnego uruchomienia i brak podwójnego wykonania.
- [ ] Niepotwierdzone sprzątanie pozostaje stanem wymagającym odzyskania; nie raportować sukcesu na podstawie samej zmiany statusu. Stop A nie odbiera trwałego przydziału ani nie zmienia B.
- [ ] Jeden rzeczywisty, zwykły przebieg na ASUS-ie, którego zakres naturalnie wymaga dłuższej pracy, dopiero po pełnej regresji. Bez ponawiania MRS-15. Odbiór potwierdza wynik, działanie w przydzielonym projekcie i rozliczenie tej samej sesji.

## 3. P0/P1 funkcjonalne: rzeczywisty Programista, nie tylko write-cli

### Co zostało potwierdzone

[checkout_command / prepare_checkout](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_exec.py) wybiera dla natywnego zapisu `write-cli`, nie gałąź `developer` w [sandbox_argv](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor.py). Ta gałąź ma inny zestaw narzędzi/ścieżek, ustawienia offline, mniejszą przestrzeń tymczasową i inny filtr gniazd. [PendingNativeStart.project_grant](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L1351-L1390) wymaga technicznego grantu bez usług. [enqueue](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L604-L639) przydziela tej ścieżce inne limity niż istniejącemu terminalowi Programisty (m.in. pamięć i CPU); obowiązują też osobne ograniczenia procesów i plików. Nie jest to dowód, że dotychczasowe Tools są niedostępne w ogóle, lecz że ich wcześniejsze odbiory nie obejmują tego konkretnego wykonawcy.

### Rekomendacja

Zdefiniować jeden kontrakt możliwości profilu, współdzielony z istniejącą izolacją DevStack. Natywny agent ma dostawać tylko rzeczywiście wdrożone, dozwolone możliwości: zwykły CLI i testy, przewidziane narzędzia DevStack, dostęp do właściwego runtime projektu oraz jawnie włączone usługi przeglądarki i prywatnej poczty. Nie deklarować ich na podstawie etykiety Programista.

Najpierw wykorzystać istniejący rejestr projektu, politykę runtime oraz sprawdzone ścieżki Tools i usług. Przejrzeć osobno wymagania systemowe zwykłych buildów (PHP, Composer, Node/Vite, testy, odpowiednia przestrzeń robocza, pamięć i procesy potomne), a następnie browser/mail i potrzebne połączenia wewnątrz projektu. Dostosować politykę zasobów do pomiaru na reprezentatywnej pracy; nie kopiować w ciemno innej gałęzi wykonawcy ani usuwać limitów i filtrów. Zachować izolację od hosta, pozostałych projektów, prywatnego GitHuba, administracji i danych poświadczeń. Dostarczanie zależności ma korzystać z istniejących kontrolowanych mechanizmów, nie z ogólnego wyłączenia ochrony sieci.

Odrębnie połączyć przydział usług cap z rzeczywistym profilem wykonawczym. Jeśli określona kombinacja nie jest jeszcze obsługiwana, panel ma to uczciwie pokazać i nie obiecywać dostępu. Obniżenie profilu lub wyłączenie usługi odbiera związane możliwości; nie wymaga nowej architektury poczty/przeglądarki. Utrzymać PHP/PATH #181, poprawkę budżetu #182 oraz file-size #183 jako regresje.

### Odbiór

- [ ] Zwykła praca na projekcie o rzeczywistej strukturze Laravel/Livewire/Flux: edycja, unprefixed Artisan, Vite/build, odpowiednie Tools i procesy potomne bez ręcznych obejść i specjalnych nazw fixture.
- [ ] Przed pracą na innym stosie potwierdzić jego potrzebne narzędzia; nie deklarować wsparcia wszystkich frameworków na podstawie jednego testu.
- [ ] Dla dostępnych usług: włączona właściwa przeglądarka/prywatna poczta i wynik w Paperclip; przy wyłączonej zgodzie odmowa, a obniżenie profilu/wyłączenie usługi działa również podczas sesji. Zachowane poprzednie testy E2.
- [ ] Na profilu RO nadal brak zapisu. Brak danych logowania w środowisku poleceń, a dostęp do projektu B/hosta i niezatwierdzonych usług pozostaje odcięty.
- [ ] Właściciel plików, prawa, rzeczywiste wyniki narzędzi, zakres diffu i sprzątanie potwierdzone. Długie budowanie lub duże widoki nie przechodzą tylko dzięki sztucznym fixture.

## 4. P1: zakładka AI i zarządzanie projektami

Wdrożone #186 poprawia prezentację potwierdzonej pracy i lokalnej blokady, nie daje jeszcze kompletnego wyboru projektu i pełnej gotowości w stanie bezczynności. #187 potwierdza fizycznie odtworzenie kanału bez wznowienia starej operacji. Wykorzystać te elementy, nie zaczynać interfejsu od nowa.

- Źródło listy projektów Paperclip: wspierany odczyt przez zaufaną integrację, bez przekazywania kluczy procesom w projekcie. Zapis wyboru przez istniejący chroniony kontroler DevStack, z weryfikacją ID, aktualnego mapowania i rewizji. Brak mapowania = Brak dostępu. Nie zgadywać tożsamości na podstawie identycznych nazw.
- Osobno pokazać: stan połączenia (także idle), dostępność dopuszczania zadań/maintenance, przydział projektu i efektywne usługi, aktywne sesje, sprzątanie/recovery. Nie utożsamiać braku pracy z rozłączeniem ani otwartego portu z gotowością. Sonda wymagająca bezczynnego ownera nie może być podstawą fałszywego alarmu podczas prawidłowej pracy. Odczyty UI nie powinny zakłócać startu (regresja #179).
- Zmiana/usunięcie powiązania wykorzystuje mechanizm z sekcji 1, nie tylko zapis formularza. Zatrzymanie pojedynczej sesji, cofnięcie projektu i awaryjne zatrzymanie integracji to osobne działania.
- Historia pozostaje osobno od aktywnych sesji. W konkretnym przypadku `paperclip_runner_destroy_after_turn` + udokumentowane skuteczne sprzątanie interpretować status dzierżawy łącznie z wynikiem i finalizacją zadania (#185). Nie zamieniać wszystkich statusów failed w sukces.
- Odbiór w Windows na rzeczywistej instalacji: wybór z listy, przeładowanie, odłączenie Paperclip, ponowne połączenie, busy/idle, różne projekty, zmiana profilu, Stop/revoke, brak kolizji z bieżącą pracą. Nie dodawać drugiego panelu zarządzania zadaniami.

## 5. P1 przed współbieżnością: poświadczenia subskrypcyjne (#100)

[ManagedCodexAuth](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_exec.py) ma prywatne środowisko i kontrolowane przekazanie po zatrzymaniu, a przypięta nakładka korzysta z mechanizmu zarządzanych poświadczeń Paperclip. Właściciel nie ma logować się przy każdym zadaniu. Nie tworzyć własnego mechanizmu logowania i nie przenosić prywatnego CODEX_HOME właściciela do projektów.

Sprawdzić wspierany cykl odnowienia i wygaśnięcia, Core writeback oraz zachowanie po błędzie zapisu/utracie połączenia. Potwierdzić, że kolejne zadanie korzysta z aktualnego poświadczenia, a przestarzała sesja nie nadpisuje nowszej wersji. Przed równoległością wyjaśnić reguły współdzielonego konta i odnowienia; preferować istniejące mechanizmy Core, nie niezależne kopie długotrwałych sekretów.

Odbiór: deterministyczne scenariusze z poświadczeniami zastępczymi, rzeczywiste odnowienie/wygaśnięcie wyłącznie wspieraną ścieżką i bez ujawniania danych konta, a przy braku możliwości naturalnego odtworzenia wyraźnie oznaczyć dowód jako niepełny. Brak płatnego API/fallbacku, sekretów w logach, checkoutach, raportach i procesach narzędzi. Błąd uwierzytelnienia zatrzymuje właściwe uruchomienie z czytelnym komunikatem, nie wywołuje pętli ponowień. Nie wymuszać ponownego logowania właściciela tylko dla sztucznego testu.

## 6. P1/P2: wieloagentowość i niezależne sesje (#100)

To nie jest wyłącznie brak testu. Obecny [owner](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_native_owner.py) ma jedną tożsamość agenta i jedną aktywną alokację na kanał; [jednostka socket](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/scripts/devstack-paperclip-native.socket) ma MaxConnections=1. Nakładka utrzymuje bieżące/poprzednie zadanie związane z konkretnym gniazdem. Natywny Runner korzysta z pojedynczego prywatnego punktu nasłuchu i konta Runnera. Należy zweryfikować wszystkie te założenia jako komplet. [writer_conflict](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/project_executor_sessions.py#L2219-L2241) już chroni przed niekontrolowanym współbieżnym zapisem w tym samym checkoutcie.

**Rekomendowany podział:** Paperclip wybiera i szereguje pracę. DevStack dopuszcza tylko zweryfikowane odrębne wykonania i chroni granicę projektu. Użyć istniejącego kontrolera sesji i trwałych identyfikatorów; zaprojektować izolację alokacji, kanałów, tożsamości procesów, prywatnego stanu Runnera i rozliczenia per run. Przegląd musi obejmować również provider SDK, chronione trasy i powiązania po stronie Paperclip. Nie wystarczy zwiększyć limitu połączeń, usunąć warunku jednej alokacji lub uruchomić kilka Runnerów ze wspólnym stanem.

Na początek zachować jednego zapisującego na fizyczny checkout. Równoległość na różnych projektach/odrębnych checkoutach jest innym przypadkiem niż współdzielony RW. Kolejka konfliktujących zapisów pozostaje po stronie Paperclip; DevStack ma kontrolę dopuszczania, nie drugą kolejkę. Współbieżny review tego samego projektu wymaga świadomej decyzji o zakresie i izolacji, nie deklaracji roli bez egzekwowania.

Odbiór: najpierw kolejna sekwencyjna praca na tym samym przydziale; później dwóch agentów na niezależnych checkoutach z równoczesnymi rzeczywistymi sesjami, Stop A przy dalszej pracy B, niezależnym stanem i rozliczeniem; revoke projektu A bez naruszenia B. Potwierdzić osobno konflikt zapisów, restart i niepewne sprzątanie, brak wpływu opóźnionych komunikatów i zachowanie poprawnego writeback subskrypcji. Nie deklarować pełnej współbieżności po sukcesie dwóch kolejnych zadań.

## 7. P1/P2: Qwen i współpraca (#106)

Stały agent Qwen pozostaje w planie, z istniejącym llama.cpp i adapterem DevStack. Nie reaktywować bezpośredniego chatu jako zastępstwa. Wybrać wspieraną integrację Paperclip na podstawie możliwości bezpiecznego egzekwowania tego samego kontraktu projektu i cyklu życia; nie wystawiać modelu na LAN ani nie tworzyć oddzielnych grantów. Zachować wcześniejszy fizyczny odbiór adaptera jako dowód komponentu.

Szkice #108, #111, #116, #119 nie są gotową produkcyjną integracją. #116 zawiera otwarty problem pozostałości nazwanej po przerwanej edycji; #119 dotyczy tworzenia nowego pliku i nie dowodzi rozwiązania tamtej ścieżki zastępowania. Przed ich zamknięciem wskazać następcę. Jeżeli nowy wykonawca nie używa starego mechanizmu, wykazać to i dodać regresję dla jego faktycznej ścieżki zapisu oraz anulowania. Odróżniać już zatwierdzoną zmianę pliku od nieukończonego artefaktu tymczasowego; Stop nie oznacza bezwarunkowego cofania wszystkich wcześniejszych edycji.

Odbiór kolejno: rzeczywisty odczyt/mała edycja z testem Qwena w Paperclip, zgodny profil i wynik; anulowanie, rzeczywisty powrót slotu modelu do bezczynności i sprzątanie; przekazanie rezultatu Qwen → Codex review w ramach zwykłych zadań; dopiero potem współbieżność zgodnie z sekcją 6. Bez modelowych prób podczas zmian innych komponentów.

## 8. Najbliższy odbiór #180: skoordynowana migracja .local (#150)

### Potwierdzone ograniczenia kandydata

- Stary [watch-hosts.ps1](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/windows/watch-hosts.ps1) nie używa v2; nowy [list-domains.py](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/scripts/list-domains.py) odracza wywołanie bez odpowiedniego formatu. Zatem aktualizacja samego Core przy starym Windows watcherze nie gwarantuje publikacji nowej nazwy. [update.sh](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/scripts/update.sh) i [apply-update.sh](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/scripts/apply-update.sh) nie są same w sobie dowodem zgodności faktycznie zainstalowanego zadania Windows ani zakończenia synchronizacji.
- Jest [istniejący pakiet migracyjny](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/windows/widgets/scripts/Migrate-DevStackWindows.ps1), który koordynuje aktualizację chronionego Hosts Event Sync i Widgets przy zatrzymanym Ubuntu. Wykorzystać go zamiast tworzyć nową usługę. [Dokumentacja cutover](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/docs/PANEL-DOMAIN-CUTOVER.md) wymaga aktualizacji Windows przed przełączeniem. #150 nadal wymienia zgodność starego formatu; uzgodnić to z celowym kontraktem v2.
- [Dokumentacja Paperclip](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/integrations/paperclip/browser-domain.md) wymaga osobnego, chronionego provisionowania przypiętego pakietu z canonical-browser i nowej konfiguracji przeglądarkowej. Core nie aktywuje sam istniejącej instancji. [canonical-browser.patch](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/integrations/paperclip/canonical-browser.patch) zmienia samo serwowanie UI; nie jest tylko ustawieniem Nginx.
- [Launcher nowych powiadomień](https://github.com/MrSSdev/DevStack/blob/9719ea110f1512c7574d9f80d9fe9db8979ddef5/scripts/windows-local-notification.ps1) buduje bezpośredni adres HTTPS, nie wymusza już wyboru okna PWA. Stare ręczne przypięcia, PWA i wcześniej dostarczone powiadomienia nie są automatycznie przepisywane. Nie mylić poprawnego adresu z działającą instalacją PWA.

### Rekomendacja do wykonania przed promocją

Wykorzystać gotowy #180 i dotychczasowe CI 14/14 na dokładnym kandydacie. Nie cofać uzgodnionych adresów: tylko devstack.local i paperclip.local jako panele; projekty pozostają .test, prywatna tożsamość transportu Runnera pozostaje niezależna. Nie obchodzić TLS, nie dodawać starego browser fallbacku i nie wystawiać paneli publicznie.

Zaprojektować jednoznaczny preflight wspieranej migracji Windows–Core–Paperclip: potwierdzenie zgodności faktycznie zarejestrowanej akcji Hosts Event Sync i oczekiwanych artefaktów przed wygaszeniem starego panelu, bez dodatkowego demona i bez ręcznych wpisów hosts. Jeżeli zwykły updater nie może sam zweryfikować tego warunku bez naruszania granic platformy, ma jasno odmówić niekompatybilnej migracji albo wskazać wspieraną ścieżkę przygotowania; nie raportować pełnego sukcesu przy nieznanym wyniku synchronizacji. Uzgodnić kryterium v2 w #150 zamiast udawać kompatybilność obu kierunków.

Przed zmianą zachować spójną możliwość powrotu do wcześniejszego działającego zestawu: Windows (task, wersja widżetów i ustawienia), Core/CA i dokładny zatwierdzony pakiet/config Paperclip z odpowiednim punktem kopii danych. Sprawdzić, które elementy można naprawdę odtworzyć wspieraną procedurą. Nie uznawać rollbacku samego Linuxa za pełny rollback Windows. Nie nadpisywać ręcznych ustawień użytkownika ani usuwać istniejących kopii. Oddzielić jednorazową migrację od późniejszej zwykłej aktualizacji.

### Odbiór #180

- [ ] Dokładny kandydat i artefakty; sprawdzenie odmowy lub jawnej procedury dla starego watchera, ponowienia/idempotencji oraz obu właściwych kolejności provisionowania.
- [ ] Aktualizacja Windows/Widgets i Core, dokładna wersja/manifest chronionego pakietu Paperclip, działający istniejący Hosts Event Sync, potwierdzony wynik (nie samo zlecenie tasku). Ręczne wpisy i domeny projektów pozostają.
- [ ] W zwykłym Edge: oba kanoniczne panele, zaufany HTTPS, logowanie i właściwy WebSocket; stare adresy nie serwują paneli. Działający projekt .test. Po zimnym starcie WSL osobna kontrola prywatnej trasy Runnera z uwierzytelnioną sondą bez projektu i bez nowego modelu.
- [ ] Faktyczne kliknięcia w skróty, widżety i nowe powiadomienia, wejścia do konkretnych stron, samodzielne PWA i web+devstack. Rozdzielić otwarcie HTTPS od zachowania samodzielnego okna; właściciel może świadomie ponownie zainstalować PWA na nowym originie.
- [ ] Obsługa niepowodzenia i udokumentowany powrót do spójnego zestawu, nie tylko test automatycznego rollbacku Core w CI.
- [ ] Nie mieszać tego odbioru z modyfikacją modelu, budżetu natywnego, poświadczeń lub uprawnień projektów.

## 9. P1/P2: eksploatacja, aktualizacje, kopie, retencja i Dot (#101)

**Aktualizowalność.** [Przypięta podstawa i nakładka](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/integrations/paperclip/native-readiness.pin) zapewniają powtarzalność, ale nie oznaczają zgodności z każdą przyszłą wersją. Zachować upstream jako bazę i możliwie małą, udokumentowaną nakładkę; korzystać z oficjalnych API/SDK, zgłaszać brakujące rozszerzenia upstream, nie rozwijać forka w ciemno. Każda aktualizacja ma potwierdzić dokładne artefakty, kompatybilność patchy, chroniony kanał, stan sesji oraz możliwość powrotu. Nie instalować kolejnej wersji w trakcie aktywnej pracy.

**Kopie i recovery.** Przed dopuszczeniem rzeczywistej pracy potwierdzić przydatny punkt kopii projektów oraz danych i konfiguracji Paperclip i kontrolowane odtworzenie w odrębnym środowisku; nie trzeba powtarzać całego systemu backupów. Przed #180 potrzebny jest punkt powrotu dla tej konkretnej migracji (sekcja 8). Nie wykonywać prób odzyskiwania na jedynej kopii rzeczywistych danych. Oddzielić wynik zadania, końcowe rozliczenie, poświadczenia i procesy.

**Retencja.** [PC-01 ledger](https://github.com/MrSSdev/DevStack/blob/84977f42da8d488808d3ea6d9c83a01c07f2f715/daemon/paperclip_pc01.py#L595-L608) zawiera historyczny limit 1024 wpisów w claim_run; nie przesądzać, że wszystkie ścieżki natywne dochodzą do identycznego limitu. Sprawdzić rzeczywiste ścieżki zapisu i rozliczenia, wzrost archiwum, danych Paperclip, katalogów sesji, tożsamości systemowych, logów i rozmiaru WSL. Wprowadzać retencję dopiero przy zachowaniu niezawodnej odmowy starych uruchomień, potwierdzonego sprzątania, granicy przydziału i recovery. Nie usuwać w ciemno stanu autoryzacji lub kopii, by odzyskać miejsce. Raportować ograniczenia przed osiągnięciem progu, nie dopiero gdy nowe zadania odmówią pracy.

**Dot z telefonu.** Dopiero osobny odbiór oficjalnie dostępnego połączenia z Paperclip (funkcjonalność i dostępność do potwierdzenia), z ograniczonym dostępem, zadaniem i wynikiem, oraz odwołaniem dostępu. Nie wystawiać panelu na publiczny Internet. Nie obiecywać funkcji konektora, której nie potwierdzono. Nie blokować lokalnej pracy Codexa/Qwena oczekiwaniem na Dot.

## 10. Kolejność i najmniejszy użyteczny odbiór

P0/P1/P2 oznaczają tu priorytet **funkcjonalnej gotowości**, nie klasyfikację podatności bezpieczeństwa. Poniższe to proponowana kolejność, nie polecenie zmiany zatwierdzonej instalacji.

| Kolejność | Wycinek | Warunek przejścia |
|---|---|---|
| 0 | #180 — bieżący odbiór, jeśli właściciel utrzymuje tę kolejność | Skoordynowany cutover, odrębna gotowość prywatna, spójny powrót. Bez ponownej próby RO/zapisu. |
| 1 | Zwykłe mapowanie projektów i powtarzalny trwały przydział (sekcja 1, minimalne UI z 4) | Zwykłe zarejestrowane projekty, dwa kolejne zadania bez ręcznej zgody, Stop i revoke. |
| 2 | Cykl życia i czas (2) + podstawowy kontrakt zasobów/CLI (3) | Rzeczywista praca poza krótkim limitem pilota, poprawne zakończenie, brak drugiej decyzji o budżecie i brak utraty izolacji. |
| 3 | Funkcjonalne Tools/usługi, panel AI, credential/recovery (3–5, 9) | Pełny zakres potrzebny pierwszemu rzeczywistemu projektowi, sprawny nadzór, znany punkt odzyskania i odpowiednia obsługa uwierzytelnienia. |
| 4 | Pierwszy rzeczywisty projekt | Jeden kontrolowany, użyteczny zakres pracy na zwykłym zarejestrowanym checkoutcie; zacząć od bezpiecznej kopii/gałęzi projektu, nie jedynej kopii danych produkcyjnych. |
| 5 | Wielu agentów, Qwen i współpraca (6–7) | Osobne dowody Qwena, przekazania pracy i współbieżności; brak konfliktujących zapisów. Przygotowania mogą biec osobno wcześniej. |
| 6 | Dot i dłuższa eksploatacja (9) | Telefon, odzyskiwanie, retencja, zasoby WSL i stabilne aktualizacje. |

Nie trzeba czekać na całą wieloagentowość, Dot czy wszystkie przyszłe frameworki, żeby jeden Codex rozpoczął kontrolowaną pracę na rzeczywistym projekcie. Trzeba natomiast zakończyć ograniczenia PC-01, które uniemożliwiają zwykłe mapowanie lub przerywają pracę, i potwierdzić możliwości potrzebne temu konkretnemu projektowi. Jeśli #180 się wydłuży, niech nie blokuje przygotowania sekcji 1–3 na oddzielnych gałęziach. Nie wdrażać równocześnie niepowiązanych zmian na ASUS-ie.

Rozdzielić małe PR implementacyjne według odpowiedzialności. Reużyć istniejące workflow, kontrolowane próby bez modelu i regresje. Po pozytywnym review dokładnego drzewa wykonywać tylko niezbędny odbiór fizyczny nowej funkcji; zachować wcześniejsze FAIL i PASS. Gdy problem znajduje się w weryfikatorze, analizować zachowany przebieg zamiast generować kolejny modelowy run. Żaden wynik CI nie zastępuje faktycznej próby Windows/WSL lub logowania subskrypcyjnego.

### Dokumentacja i porządek repozytorium

Po uzgodnieniu niniejszego planu z właścicielem dopisać małe, mierzalne pozycje do istniejących #100/#106/#101/#150, zamiast otwierać wiele nakładających się zgłoszeń. Uzgodnić nagłówki README, ROADMAP i ASUS/PLAN z ostatnim fizycznym odbiorem, a po migracji z nowym stanem. Oznaczyć #151/#152 jako zastąpione przez #180 po potwierdzeniu następstwa. W starszych szkicach pilota i Qwena wskazywać przejęte testy albo zachowane otwarte przypadki; nie zamykać masowo na podstawie liczby zielonych przebiegów. #61 rozliczyć na istniejącym fizycznym dowodzie, bez powtarzania go. #184 zachować udokumentowaną niepewność przyczyny wcześniejszych awarii Svelte; nie nazywać ponownego PASS zdiagnozowaną naprawą. Świadomie pominięte A2+/A3+/D4 pozostają pominięte, nie przyznawać im nowego PASS.

**Decyzja do zatwierdzenia:** trwały przydział pozostaje jedyną decyzją właściciela o dostępie. Paperclip prowadzi zadanie i jego rzeczywisty budżet. DevStack izoluje wykonanie i skutecznie zamyka zasoby. Usunąć zależność normalnej pracy od uproszczeń PC-01 przez wspierany kontrakt, a nie przez osłabienie kontroli. Niniejszy PR dokumentuje zalecenia; nie zmienia implementacji, istniejących PR, issue, instalacji ani statusów odbioru.
