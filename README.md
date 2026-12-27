# Pracownia prywatności

Lokalna aplikacja do odwracalnej pseudonimizacji nagrań. Operator wybiera kategorie maskowania oraz retencję. Oryginał można odzyskać, gdy materiał jeszcze podlega retencji i operator ma uprawnienie `media:decrypt`.

## Uruchomienie

Wymagane są Python 3.11 lub 3.12, Node.js 22, FFmpeg z `libx264` i `libmp3lame` oraz Tesseract 5. Sprawdź w terminalu `ffmpeg -version`, `ffprobe -version` i `tesseract --version`. Możesz też podać ścieżki do programów w `.env`.

Uruchom w katalogu projektu w PowerShellu.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe scripts/setup.py init
.\.venv\Scripts\python.exe scripts/setup.py models
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend
```

Na Linuksie lub macOS użyj `python3 -m venv .venv`, a później `.venv/bin/python` zamiast ścieżki Windows. Instalator pobiera około 180 MB wag i weryfikuje ich SHA-256. SQLite jest domyślną bazą. Zewnętrzny PostgreSQL pozostaje dostępny po ustawieniu `DATABASE_URL` i uruchomieniu usługi `db` z Docker Compose. Backend pracuje w jednym procesie, w którym trzymane są wzorce reportera i podgląd RTSP.

Uruchom frontend w drugim terminalu w katalogu projektu.

```text
npm --prefix frontend ci
npm --prefix frontend run dev
```

Otwórz [http://localhost:5173](http://localhost:5173). Skrypt `init` wyświetla hasło i klucz TOTP konta `admin`. Dodaj klucz do aplikacji uwierzytelniającej jako kod sześciocyfrowy zmieniany co 30 sekund. Przy rejestracji zwykłego użytkownika aplikacja pokazuje także kod QR.

Jeśli masz dotychczasową bazę, zachowaj ustawienia połączenia oraz klucze z `.env`. Uzupełnij nowe opcje według `.env.example` i uruchom backend, aby dodał tabele. Istniejącemu kontu ustaw klucz poleceniem `python scripts/setup.py totp LOGIN`.

## Przetwarzanie plików

1. Wybierz jeden lub kilka plików MP4, MOV lub MP3. Materiał może trwać do 30 minut. Wideo H.264 lub H.265 może mieć od 720p do UHD 4K, także w orientacji pionowej. Domyślny limit rozmiaru to 2 GB.
2. Zaznacz twarze, napisy z tablicami lub głos. Ustaw język i retencję (5 sekund do 7 dni). W polu fraz możesz wskazać rozdzielone przecinkami słowa i zwroty do wyciszenia.
3. Po zakończeniu sprawdź podgląd i pobierz wynik. Czytelny raport PDF możesz pobrać dla wybranego pliku lub globalnie. Zawiera liczniki detekcji, słów, bajty wejścia i wyjścia oraz czas względem długości materiału.
4. Uprawniony operator może pobrać odszyfrowany oryginał bajt w bajt. W RTSP oryginałem jest nagranie przechwyconej transmisji.

### Reporter

Administrator lokalnie potwierdza sprawdzony rekord zgody.

```text
python scripts/setup.py allow-reporter admin reporter1 zgoda-001
```

W panelu **Wzorce reportera** podaj `reporter1` i `zgoda-001`. Wgraj wyraźne zdjęcie jednej osoby. Można dodać kilka ujęć w różnych profilach. Aby zachować głos, dodaj też czystą próbkę mowy tej osoby o długości około 5–20 sekund. Zaznacz wyjątek w formularzu przetwarzania. Głos jest zachowywany tylko w odcinkach dopasowanych do wzorca. Niepewne odcinki i wykryte nakładanie się mówców podlegają modyfikacji.

### RTSP

W `RTSP_ALLOWED_HOSTS` wpisz dozwolone hosty w formie tablicy JSON, uwzględniając podany w adresie port. Przykładowa wartość to `["127.0.0.1:8554"]`. Po restarcie backendu wybierz **Strumień RTSP** i podaj adres wejściowy oraz długość sesji. Podgląd pokazuje przetworzone klatki. Pełny zapis jest dostępny po zakończeniu sesji.

Do publikacji przetworzonego obrazu i dźwięku uruchom lokalny serwer [MediaMTX](https://github.com/bluenviron/mediamtx) i ustaw `RTSP_OUTPUT_URL=rtsp://127.0.0.1:8554/wynik`. W odbiorniku otwórz adres `rtsp://127.0.0.1:8554/wynik/IDENTYFIKATOR`, gdzie identyfikator jest widoczny w panelu podczas sesji.

Do próby można wysłać zapętlony materiał ze źródła symulowanej kamery.

```text
ffmpeg -re -stream_loop -1 -i test.mp4 -c:v libx264 -preset ultrafast -force_key_frames "expr:gte(t,n_forced)" -c:a aac -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:8554/wejscie
```

Domyślne tempo transmisji to 5 kl./s i fragmenty długości 2 sekund. Każda publikowana klatka przechodzi przez wybrane detektory. Opóźnienie zależy od źródła, sprzętu i wybranych kategorii. Raport RTSP podaje czas od przechwycenia fragmentu do jego przekazania. Pomiar od kamery do odtwarzacza wykonaj na docelowym sprzęcie.

### Zapis i retencja

Magazyn szyfruje wejście, wynik i kopię odzyskiwania blokami AES-256-GCM. Katalog roboczy FFmpeg jest usuwany po zadaniu. Jeżeli lokalny dysk roboczy ma również być szyfrowany, ustaw `MEDIA_WORK_ROOT` i zmienną `TEMP` na Windowsie lub `TMPDIR` na Linuksie na odpowiedni wolumin. Po wygaśnięciu czasu aplikacja od razu odmawia pobrania. Harmonogram usuwa pliki podczas najbliższego przebiegu, domyślnie co sekundę. W statystykach globalnych pozostają liczniki przebiegów.

## Architektura

| Funkcja | Implementacja |
| --- | --- |
| Twarze i tablice | Lokalne modele YOLOv8 w ONNX, śledzenie twarzy według IoU, maski z marginesem |
| Napisy | Detektor PP-OCR i próbkowane rozpoznawanie przez Tesseract PL/EN |
| Głos | Whisper PL/EN z czasami słów, przesunięcie wysokości i wyciszanie fraz |
| Reporter | YuNet i SFace dla zdjęcia, diarizacja i WeSpeaker dla głosu |
| Media | FastAPI, FFmpeg, PyAV i polski interfejs React |
| Dane | SQLAlchemy, AES-256-GCM, retencja, dziennik audytowy i TOTP |

Przypięte wersje wag i odnośniki znajdują się w `scripts/setup.py`.

## Testy i cele DIW

```text
python -m pip install -r backend/requirements-dev.txt
python -m pytest -q
npm --prefix frontend run build
```

Polecenie `python scripts/benchmark.py dane.json` mierzy recall twarzy, tablic i napisów przy dopasowaniu jeden do jednego z IoU ≥ 0,5 oraz WER z transkrypcji referencyjnych. Ścieżki są względem pliku JSON. Wprowadź ręczne oznaczenia w kolejności `[x1, y1, x2, y2]`. Każda kategoria musi zawierać dane referencyjne.

```json
{
  "images": [
    {
      "file": "klatka.png",
      "face": [[20, 30, 180, 220]],
      "plate": [[480, 400, 650, 440]],
      "text": [[150, 50, 440, 100]]
    }
  ],
  "audio": [
    {"file": "audio-pl.wav", "language": "pl", "transcript": "Ręcznie przepisany tekst."},
    {"file": "audio-en.wav", "language": "en", "transcript": "A reference transcript."}
  ]
}
```

Cele projektu to recall ≥97% dla twarzy, ≥95% dla tablic i napisów oraz WER ≤10%. Testy KPI z pytest użyją własnego zbioru przy `PYTHONPATH=scripts`, `AI_BENCHMARK_PROVIDER=benchmark:measured_kpis` i `BENCHMARK_DATASET` ustawionym na ścieżkę JSON. Skuteczność na docelowych nagraniach, opóźnienie na docelowym sprzęcie i pełna zgodność z WCAG 2.1 AA wymagają osobnej walidacji.
