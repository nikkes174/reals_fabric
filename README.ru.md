# Reels Fabric

Локальная оболочка Codex для существующего движка IT Reelsmaker. Монтаж выполняют исходные Python-скрипты и Remotion kit; адаптер хранит задачи изолированно в `workspace/jobs/`.

## Установка на Windows 10/11

Нужны Python 3.12.x, Node.js 18+ и npm, FFmpeg с `ffprobe`. HyperFrames `0.10.43` использует Node.js 22.19+; если он недоступен, остаётся рабочим Remotion pipeline. CUDA не требуется: распознавание речи работает на CPU. PowerShell из корня проекта:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup.ps1
```

Установщик создаёт локальное `.venv` на Python 3.12, ставит недостающие зависимости, генерирует Remotion starter через настоящий `kit.py new` и устанавливает закреплённые npm-пакеты. Если Google Chrome установлен, HyperFrames получает его путь через `HYPERFRAMES_BROWSER_PATH`; отдельный Chromium нужен только при отсутствии системного браузера. Глобальные Python/npm пакеты не устанавливаются. Запуск `fabric.py` через другой Python автоматически переключается на проектную `.venv`, когда она создана.

Относительные пути CLI разрешаются от корня репозитория, поэтому проект можно указать из любого текущего каталога. `fabric.py browser check` проверяет запуск, WebGL, аппаратное ускорение, HyperFrames WebM capture и alpha; результат кэшируется по версиям движка/браузера и GPU-конфигурации. В Windows Codex/OpenCode используют локальный runner, если браузер не стартует в песочнице. Его однократная пользовательская установка через `scripts/install_render_runner.ps1` требует явного разрешения. После установки агент самостоятельно отправляет и мониторит задания, без отдельного запуска PowerShell для каждого видео.

Доступны монтажные профили `interior_premium`, `expert_reels`, `product_advertising`, `cinematic` и `sports_dynamic`:

```powershell
.\.venv\Scripts\python.exe fabric.py presets list
.\.venv\Scripts\python.exe fabric.py presets apply interior_premium --job demo-001
```

Профили различаются guardrails камеры, переходов, графики, типографики и звука. Timeline-проект передаёт значения через `creative_metrics`; профиль ограничивает Remotion/ReelKit контроллеры и проверяет объявленные значения перед рендером. Для HyperFrames доступны те же параметры через `window.__REALS_FABRIC_CREATIVE__`; авторский HTML обязан подключить их к собственным контроллерам. Произвольный JS/React статически не анализируется. Ручной визуальный просмотр по-прежнему нужен.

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

Reels Fabric сохраняет прежний Remotion/ReelKit workflow и добавляет локальный HyperFrames для HTML-анимации, Motion Graphics и сцен с прозрачностью. HyperFrames CLI и GSAP закреплены в `config/hyperframes.dependencies.json`; требуется Node.js 22.19+. Установщик не обновляет Node автоматически, выводит инструкцию и оставляет Remotion доступным. После установки он копирует GSAP и лицензию в demo-проекты, устанавливает Chromium и проверяет девять официальных Agent Skills.

Подробно: [инструкция HyperFrames](docs/hyperframes.md). Быстрые команды:

```powershell
python fabric.py engines
python fabric.py effects --query chart
python fabric.py motion --id promo --resolution portrait
python fabric.py render --project workspace/projects/promo
python fabric.py runner submit --project workspace/projects/promo --performance balanced
python fabric.py runner status --id <job-id>
python fabric.py runner logs --id <job-id>
python fabric.py runner result --id <job-id>
python fabric.py preview --project workspace/projects/promo
python fabric.py render --project examples/hyperframes/hybrid-demo
python fabric.py render --project workspace/projects/promo --quick-preview
python fabric.py cancel --project workspace/projects/promo
python fabric.py reference --video reals_files/reference.mp4 --export
python fabric.py style-profile --brand pattaya-days --reference workspace/references/<id>/analysis.json
python fabric.py topic add --brand pattaya-days --title "Новая тема" --category "Интерьер"
```

Гибридные проекты используют `fabric.timeline.json`, целые кадры и отдельную папку на проект. Сцены Remotion/HyperFrames кэшируются по HTML/CSS/JS-зависимостям и проверенным медиа; `--scene <id>` принудительно перерисовывает выбранную сцену. Аудиозадержка задаётся в кадрах и переводится в сэмплы 48 кГц; поддерживаются fades и ducking. FFmpeg-переходы требуют явного overlap, входящих сцен и длительности в кадрах. Короткий источник требует `hold_last_frame: true`, длинный — `trim_source: true`. Быстрый предпросмотр сохраняется отдельно от финального MP4. После рендера `.fabric/quality-report.json` и контактный лист фиксируют технические проверки и измеренные LUFS/true peak; визуальная оценка остаётся отдельным этапом. Общий микс задаётся в `audio_tracks`; для voice-led ролика `audio_master: true` использует существующий мастеринг `master_audio.py` один раз.

`fabric.py reference --video ...` формирует хешированный пакет с кадрами, переходами, метаданными, транскрипцией (если доступна локальная Faster Whisper модель), раскадровкой и contact sheet. ZIP по умолчанию не содержит аудио; добавляйте его только явным флагом `--include-audio`. `style-profile` дополняет существующий `brand.json` измерениями из референсов и помечает непроверенные визуальные поля. Реестр `topic` хранит опубликованные темы, а статистику — только если её предоставили.

В `.agents/skills/` лежат девять официальных HyperFrames Agent Skills, закреплённых на `v0.10.43`, и отдельная инструкция Reels Fabric. Пакет HyperFrames распространяется под Apache-2.0; облачный рендер и платные сервисы не требуются.

В `examples/hyperframes/` лежат Motion Graphics, Hybrid-проект и `catalog-demo` с официальными `chromatic-radial-split`, `carousel-orbit-1` и `data-chart` блоками. Они используют установленный официальный CLI и существующий Remotion `ReelKit`. `fabric.py doctor` показывает наличие зависимостей обоих движков; он не запускает демонстрационный рендер. Если npm-пакет не установлен из-за версии Node или недоступной сети, существующие команды Reels/Remotion продолжают работать.
