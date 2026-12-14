# Reels Fabric

Локальная оболочка Codex для существующего движка IT Reelsmaker. Монтаж выполняют исходные Python-скрипты и Remotion kit; адаптер хранит задачи изолированно в `workspace/jobs/`.

## Установка на Windows 10/11

Нужны Python 3.10+, Node.js 18+ и npm, FFmpeg с `ffprobe`. CUDA не требуется: распознавание речи работает на CPU. PowerShell из корня проекта:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup.ps1
```

Установщик создаёт локальное `.venv`, ставит зависимости в неё, генерирует Remotion starter через настоящий `kit.py new`, устанавливает npm-пакеты локально, копирует пример конфигурации только если рабочей конфигурации ещё нет и пытается проверить браузер Remotion. Глобальные Python/npm пакеты не устанавливаются.

Проверить окружение:

```powershell
.\.venv\Scripts\python.exe fabric.py doctor
```

## Первый ролик с отдельным голосом

Создайте задачу и скопируйте клиентские исходники в её `input/`:

```powershell
.\.venv\Scripts\python.exe fabric.py create-job --id demo-001
Copy-Item 'D:\media\video.mp4' 'workspace\jobs\demo-001\input\video.mp4'
Copy-Item 'D:\media\voice.mp3' 'workspace\jobs\demo-001\input\voice.mp3'
```

Откройте `workspace/jobs/demo-001/job.json`: укажите имена входных файлов, язык, бренд, стиль (`premium`, `dynamic`, `advertising`), музыку/логотип при наличии и режим подтверждения. Запустите анализ:

```powershell
.\.venv\Scripts\python.exe fabric.py inspect --job demo-001
```

Локальный `faster-whisper` создаст временную расшифровку слов. Извлечённые кадры и контактные листы попадут в `work/edit/demo-001/frames/`. Codex читает транскрипт и кадры, строит семантический монтажный план и заполняет `workspace/edit/demo-001/cut.json` согласно `plugins/it-reelsmaker/skills/it-reelsmaker/references/no-speaker.md`. Затем выполните:

```powershell
.\.venv\Scripts\python.exe fabric.py plan --job demo-001
```

Для `approval_mode: manual` покажите план и получите подтверждение пользователя. После подтверждения запишите `{ "approved": true }` в `workspace/jobs/demo-001/work/approved.json`, затем:

```powershell
.\.venv\Scripts\python.exe fabric.py render --job demo-001
.\.venv\Scripts\python.exe fabric.py status --job demo-001
```

Готовые `final.mp4`, `subtitles.srt`, `report.json` — в `workspace/jobs/demo-001/output/`. `status.json` содержит текущий статус. `cancel --job demo-001` останавливает задачу только пока команда `fabric.py` с активным дочерним процессом работает в том же процессе оболочки; после отдельного запуска `cancel` активный процесс не обнаруживается.

## Стили

- `premium` сопоставляется с `Marker`, минимальной интенсивностью, спокойной типографикой.
- `dynamic` сопоставляется с `Marker`, активной интенсивностью и акцентными субтитрами.
- `advertising` сопоставляется с `Brand` и профилем `ad`, требующим CTA.

Оригинальные стили, профили и brand tone остаются источником ограничений. Не ставьте факты или CTA, которых нет в задании/брендовых материалах.

## Кодирование и лимиты

`config/reels-fabric.json` создаётся из `.example.json` один раз. CPU Ryzen 5 2600 и 17 GB RAM поддерживаются конфигурацией Whisper `small`, `int8` и concurrency 2; реальная скорость зависит от длины аудио и свободной памяти. Рендер Remotion на длинном видео может занять значительное время.

Face detection требует отдельно OpenCV и файла модели YuNet. `rembg` и его модель нужны только для вырезания фигур. Эти компоненты не обязательны. Интернет-функции находятся в отдельном skill `reels-fabric-online` и выключены по умолчанию.

## Лицензии

Сохранены оригинальные лицензии и атрибуция IT Reelsmaker. Ознакомьтесь с лицензией Remotion и условиями пакетов перед коммерческим развёртыванием. В движке есть опциональные сторонние сервисы и платные возможности, но эта локальная конфигурация их не включает. Для онлайн-источников/генерации требуется отдельное разрешение пользователя и соблюдение лицензий/цен.

## Ограничения адаптера

Существующий движок ожидает `edit/<id>/`. Адаптер связывает `workspace/jobs/<id>` с отдельным `workspace/edit/<id>`, не меняя исходный формат. Python CLI не придумывает смысловые решения: Codex должен сопоставить речь и кадры, заполнить cut/picture blocks и вручную проверить экспорт. Расширенные проверки лиц, громкости, синхронизации и повреждённых кадров выполняются только если их исходные модели/инструменты доступны. Не заявляйте об успешном монтаже без корректного MP4, проверенного через `ffprobe`.

## HyperFrames и гибридные проекты

Reels Fabric сохраняет прежний Remotion/ReelKit для Reels и voiceover и добавляет локальный HyperFrames для HTML-анимации, Motion Graphics и сцен с прозрачностью. HyperFrames CLI закреплён в `config/hyperframes.dependencies.json`; для него нужен Node.js 22.19+. Установщик не обновляет Node автоматически и не мешает Remotion, если эта версия не установлена.

Подробно: [инструкция HyperFrames](docs/hyperframes.md). Быстрые команды:

```powershell
python fabric.py engines
python fabric.py effects --query chart
python fabric.py motion --id promo --resolution portrait
python fabric.py render --project workspace/projects/promo
python fabric.py preview --project workspace/projects/promo
python fabric.py render --project examples/hyperframes/hybrid-demo
```

Гибридные проекты используют `fabric.timeline.json`, целые кадры и отдельную папку на проект. Сцены Remotion/HyperFrames кэшируются в `.fabric/cache/scenes/`; `--scene <id>` принудительно перерисовывает выбранную сцену. Общий микс задаётся в `audio_tracks`; для voice-led ролика `audio_master: true` повторно использует существующий мастеринг `master_audio.py`. `fabric.py effects --engine all` показывает официальный каталог HyperFrames и текущие компоненты ReelKit; локальное добавление компонента доступно для официальных HyperFrames ID. В `.agents/skills/` лежат девять официальных HyperFrames Agent Skills, закреплённых на `v0.10.43`, и отдельная инструкция Reels Fabric. Пакет HyperFrames распространяется под Apache-2.0; облачный рендер и платные сервисы не требуются.

В `examples/hyperframes/` лежат Motion Graphics, Hybrid-проект и `catalog-demo` с официальными `chromatic-radial-split`, `carousel-orbit-1` и `data-chart` блоками. Они используют установленный официальный CLI и существующий Remotion `ReelKit`. `fabric.py doctor` показывает наличие зависимостей обоих движков; он не запускает демонстрационный рендер. Если npm-пакет не установлен из-за версии Node или недоступной сети, существующие команды Reels/Remotion продолжают работать.
