# messy-lyrics-embedder

[English](README.md) | [Русский](README.ru.md)

Умный консольный Python-скрипт и **Android-приложение (APK)** для автоматического поиска и вшивания обычных или синхронизированных (LRC с таймкодами) текстов песен из бесплатной базы [LRCLIB](https://lrclib.net) в локальные **MP3, FLAC, OGG и M4A** файлы. Создан специально для **«грязных» домашних музыкальных библиотек**.

## Приложение для Android / Samsung (APK)

Скачайте готовый `.apk` для телефона со страницы **[GitHub Releases](https://github.com/Slavanosik/messy-lyrics-embedder/releases/latest)** (`messy-lyrics-embedder-v2.0.0.apk`, Android 8.0+, `arm64-v8a` и `armeabi-v7a`).

- **Быстрый режим (один или несколько треков):** работает **без** полного доступа к памяти — скачали песню на телефон, выбрали файл и сразу вшили текст.
- **Сканирование папки:** проверка `Music` или `Download` с инкрементальным кешем (`lyrics_progress.json`) — при появлении новой песни старые треки пропускаются за доли секунды.
- **Караоке в AIMP:** включите **«Таймкоды LRC»**, чтобы вшить `[мм:сс.хх]` прямо в теги `USLT` / `LYRICS`. Если AIMP ещё хранит старый кеш `(no lyrics)`, нажмите в плейлисте **«Обновить информацию из тегов»**.
- **Сборка из исходников:**
  ```bash
  cd android
  ./gradlew assembleRelease
  ```

## Чем отличается от обычных теггеров?

Большинство утилит для текстов ожидают идеально заполненные теги `Artist` / `Title`. В реальных папках с музыкой всё иначе — `messy-lyrics-embedder` умеет с этим справляться:

- **Сам чистит мусорные имена файлов и теги:**
  - Водяные знаки сайтов (`(hitmos.fm)`, `(www.lightaudio.ru)`, `(SkySound.cc)`, `[muzmo.ru]` и т.д.) и битрейт (`(256 kbps)`).
  - Цифровые ID-хвосты (`Artist_-_Track_80612691.mp3`) и суффиксы копий (`(1)`).
  - URL-кодировку (`MGMT%20%e2%80%94%20Little%20Dark%20Age.mp3`).
  - Декоративные Unicode-шрифты (`𝐓𝐘𝐋𝐄𝐑, 𝐓𝐇𝐄 𝐂𝐑𝐄𝐀𝐓𝐎𝐑 - 𝐍𝐄𝐖 𝐌𝐀𝐆𝐈𝐂 𝐖𝐀𝐍𝐃`).
  - Slug-имена без пробелов и тегов (`artist-artist-song-name-76.mp3`) с удалением дублирующегося префикса.
  - Перепутанные местами `Исполнитель - Название` и кириллицу/транслит.
- **Вычищает рекламный спам из тегов:** распознаёт рекламные ссылки сайтов внутри существующего тега `USLT` (например, `http://muzmo.ru - Бесплатная музыка!`) и заменяет их на настоящий текст песни, не трогая уже существующие корректные тексты.
- **Защита от ложных текстов на инструменталах и звуковых эффектах:**
  - Пропускает короткие звуки и уведомления (`--min-duration`, по умолчанию `25` сек).
  - Пропускает треки с пометкой `Instrumental` (включая `_Instrumental_` и URL-кодированный `%28Instrumental%29`).
  - Учитывает флаг `instrumental` в LRCLIB и сверяет длительность и совпадение автора/названия.
- **Совместимость с плеерами (включая AIMP на Android и Windows):**
  - **MP3:** записывает `USLT` в **UTF-16** с сохранением версии ID3 (v2.3/v2.4), обложек и остальных тегов.
  - **FLAC / OGG:** записывает Vorbis-тег `LYRICS` в UTF-8.
  - **M4A:** записывает тег `©lyr`.
  - **Режим караоке (`--synced`):** вшивает LRC-таймкоды `[мм:сс.хх]` прямо в `USLT` / `LYRICS` — AIMP автоматически подхватывает их и включает прокрутку строк под музыку.
- **Удобен для больших коллекций:** поддержка возобновления (`--progress-file`), подробный JSON-отчёт (`--report-file`), пробный запуск (`--dry-run`) и экспорт только обновлённых треков в отдельную папку (`--export-updated`) для быстрой перекидки на телефон.

## Установка

Требуется Python 3.9+.

```bash
git clone https://github.com/Slavanosik/messy-lyrics-embedder.git
cd messy-lyrics-embedder
pip install -r requirements.txt
```

## Примеры использования

### 1. Пробный прогон без изменения файлов (`--dry-run`)

```bash
python embed_lyrics.py "D:\Music" --dry-run --limit 20
```

### 2. Основная обработка всей папки (с сохранением прогресса и отчёта)

```bash
python embed_lyrics.py "D:\Music" --recursive --workers 3 --progress-file progress.json --report-file report.json
```

### 3. Вшить тексты с таймкодами `[мм:сс.хх]` (для караоке / минусовок)

```bash
python embed_lyrics.py "D:\Music" --synced
```

### 4. Собрать только обновлённые файлы в отдельную папку (для переноса на телефон)

```bash
python embed_lyrics.py "D:\Music" --progress-file progress.json --export-updated "D:\UpdatedMusic"
```

### 5. Ручной маппинг для «сырых» игровых файлов (`--custom-map`)

Если в папке есть игровые `.ogg` файлы с техническими именами без тегов (см. [`examples/custom_map.example.json`](examples/custom_map.example.json)):

```json
{
  "dontforget.ogg": {
    "artist": "Toby Fox",
    "title": "Don't Forget",
    "synced": true
  }
}
```

```bash
python embed_lyrics.py "D:\Music" --custom-map examples/custom_map.example.json
```

> **Совет для AIMP на Android:** после копирования обновлённых файлов на смартфон откройте плейлист → меню (`⋮`) → **«Обновить информацию из тегов»**, чтобы сбросить старый кеш `(no lyrics)`.

## Запуск тестов

```bash
python -m unittest discover -s tests -v
```

## Лицензия

[MIT](LICENSE)
