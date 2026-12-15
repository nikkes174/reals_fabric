# Локальный HyperFrames в Reels Fabric

Reels Fabric сохраняет существующий voiceover/Reels пайплайн Remotion и добавляет официальный локальный HyperFrames CLI для HTML/CSS/JavaScript-композиций. Версия CLI закреплена в `config/hyperframes.dependencies.json`; upstream требует Node.js 22.19+ и FFmpeg. Установка идемпотентна и размещает npm-пакет в `runtime/hyperframes/`. Если установлен более старый Node.js или HyperFrames не установился, существующий Remotion workflow доступен отдельно.

HyperFrames — проект HeyGen под Apache-2.0: [исходный код](https://github.com/heygen-com/hyperframes), [введение](https://hyperframes.heygen.com/introduction), [каталог data-chart](https://hyperframes.heygen.com/catalog/blocks/data-chart), [примеры](https://hyperframes.heygen.com/examples). Текст лицензии закреплён в [licenses/HyperFrames-LICENSE-0.10.43.txt](../licenses/HyperFrames-LICENSE-0.10.43.txt), а происхождение компонентов — в [licenses/THIRD_PARTY_NOTICES.md](../licenses/THIRD_PARTY_NOTICES.md). Рендер и Studio preview запускаются локально. HeyGen Cloud, cloud render, платные генерации и API не требуются.

## Команды

```powershell
python fabric.py doctor
python fabric.py engines
python fabric.py effects --query chart
python fabric.py effects --category transitions
python fabric.py effects --engine remotion
python fabric.py effects --engine all
python fabric.py effects --add <официальный-id> --project workspace/projects/<id>
python fabric.py skills
python fabric.py motion --id product-intro --resolution portrait
python fabric.py preview --project workspace/projects/product-intro
python fabric.py render --project workspace/projects/product-intro
python fabric.py render --project examples/hyperframes/hybrid-demo --scene hyperframes-main
python fabric.py reference --video reals_files/reference.mp4
python fabric.py reference --video reals_files/reference.mp4 --export
python fabric.py reference --video reals_files/reference.mp4 --export --include-audio
python fabric.py style-profile --brand pattaya-days --reference workspace/references/<reference-id>/analysis.json
python fabric.py topic add --brand pattaya-days --title "Не украшай ёлку, пока не узнаешь это!" --category "Новогодний интерьер"
python fabric.py render --project workspace/projects/promo --quick-preview
python fabric.py cancel --project workspace/projects/promo
python fabric.py website --url https://example.com --project workspace/projects/product-intro
```

`effects` запрашивает живой официальный registry через `hyperframes catalog`; установка проходит через `hyperframes add`. Каталог недоступен без установленного CLI и сетевого доступа к registry. В `examples/hyperframes/catalog-demo` используются официальные `chromatic-radial-split`, `carousel-orbit-1` и `data-chart`; происхождение компонентов закреплено в `hyperframes.lock.json`. Каталоговые блоки и их медиа могут иметь отдельные условия использования. Локальный reference workflow сохраняет исходные измерения HyperFrames, FFmpeg cuts, ключевые кадры, кадры переходов, аудио, раскадровку и ZIP. Если локальная Faster Whisper/model недоступны, transcript получает явный статус недоступности. Стиль, типографику и семантику подтверждает агент по кадрам. `website` использует официальный `hyperframes capture` после передачи пользователем URL и сохраняет захват в папке проекта.

## Универсальный таймлайн

Проекты с несколькими рендерами содержат `fabric.timeline.json` и лежат каждый в отдельном каталоге. Старый `job.json` не меняется. Схема и примеры — `schemas/timeline.schema.json` и `examples/hyperframes/`.

```json
{
  "schema_version": 1,
  "project": "promo",
  "mode": "promo",
  "engine": "hybrid",
  "width": 1080,
  "height": 1920,
  "fps": 30,
  "duration_frames": 300,
  "scenes": [
    {"id":"intro","engine":"hyperframes","kind":"video","composition":"compositions/intro.html","duration_frames":90},
    {"id":"main","engine":"remotion","kind":"video","composition_id":"ReelKit","props":"reelkit-props.json","start_frame":75,"duration_frames":225},
    {"id":"logo","engine":"hyperframes","kind":"overlay","composition":"compositions/logo.html","start_frame":240,"duration_frames":60}
  ],
  "transitions": [
    {"from_scene":"intro","to_scene":"main","type":"fade","duration_frames":15}
  ],
  "audio_tracks": [],
  "output": "output/final.mp4"
}
```

Порядок и длительность задаются целыми кадрами. Без transition полноэкранные сцены должны идти подряд. Явный FFmpeg transition перекрывает соседние сцены; установите `start_frame` следующей сцены равным концу предыдущей минус `duration_frames`. Общая длительность включает overlap один раз, поэтому нет скрытого сокращения ролика. Overlay-сцены используют WebM alpha; фактические декодированные alpha-пиксели проверяются до сборки. Общие voiceover/music/SFX перечисляются в `audio_tracks`, чтобы мастерить их один раз. Сборщик переносит embedded audio исходных клипов в финал при включённом `scene_audio`.

В `assets` перечисляйте файлы, которые композиция загружает динамически. Ключ кэша рекурсивно учитывает локальные HTML/CSS/JS зависимости, props/source, locks, brand files, параметры сцены, canvas/FPS и версию движка. Перед повторным использованием медиа проверяется через FFprobe; некорректный/неполный кэш пересоздаётся. `--scene id` принудительно перерендеривает выбранную сцену, остальные пригодные сцены остаются в `.fabric/cache/scenes/`. Для каждого проекта кэш и отчёты остаются в его каталоге. Длительности источника проверяются: разрешённый trim задавайте `trim_source: true`, разрешённый стоп-кадр — `hold_last_frame: true`.

Общий voiceover/music/SFX mix задаётся в `audio_tracks`. Смещения переводятся в сэмплы 48 кГц, разные исходные sample rates ресемплируются, а проектная длительность обрезает общий микс. `fade_in_frames`, `fade_out_frames`, `role` и `audio_ducking` задают fade и ducking музыки под дорожкой `role: voice`. Для voice-led проекта можно добавить `"audio_master": true`: финальный микс проходит через существующий `master_audio.py` один раз; результат проверяется до замены временного рендера. В `scene_audio: auto` embedded audio сохраняется, если общий микс не задан; `include` смешивает их явно, `mute` удаляет.

## Профиль бренда и темы

`fabric.py style-profile --brand <slug> --reference <analysis.json>` добавляет измеренную палитру и темп сцен к существующему `workspace/brands/<slug>/brand.json`. Повторите `--reference` для нескольких референсов. Типографика, камера, эффекты, музыка и CTA остаются `pending_agent_review`, пока их не проверят по кадрам. Команда `fabric.py topic add --brand <slug> --title ...` записывает опубликованную тему; `fabric.py topic list --brand <slug>` показывает реестр. Просмотры и удержание вводятся как `--statistics` только при наличии реальных данных.

## Производительность, отмена и QC

`--performance low|balanced|high|auto` выбирает профиль рендера. `--quick-preview` пишет отдельный MP4 в `.fabric/preview/quick-preview.mp4` и не заменяет финальный мастер. В любой момент активный проект можно отменить через `fabric.py cancel --project <folder>`; остановка проверяет владельца процесса и затрагивает только его дерево, сохраняя завершённые сцены кэша. После сборки `.fabric/quality-report.json` содержит FFprobe-проверки, измерения интегральной громкости/true peak и контактный лист из итогового видео. Контактный лист — материал для визуального просмотра; `visual_review_status` остаётся `pending_visual_inspection`, пока агент не осмотрит его.

Доступны чётные размеры и FPS 24, 25, 30, 50, 60. Исходные материалы должны находиться в каталоге проекта и всегда только читаются. HyperFrames HTML-композиция сверяется с разрешением и длительностью сцены до рендера; Remotion получает explicit fps/canvas/frames overrides. Для нескольких сцен FFmpeg один раз нормализует и собирает финальную ленту; одиночный совместимый H.264 файл копируется без повторного кодирования.

## Предпросмотр, эффекты и навыки

Для одной HyperFrames/Remotion композиции используется соответствующий Studio/preview. Hybrid preview собирает локальное видео; общего интерактивного таймлайна двух Studio в текущей версии нет. Перед экспортом adapter выполняет официальный `hyperframes lint --json`; композиции сверяются с canvas и длительностью кадрами. Установщик копирует закреплённый GSAP и лицензию из локального npm-пакета в демо-проекты; Google Fonts заменены локальными системными fallback-ами, поэтому сами demos не требуют внешнего CDN во время рендера. Полный `hyperframes check --json` запускается отдельно для browser, layout, motion и WCAG проверок.

Инструкция Codex находится в `.agents/skills/reels-fabric-hyperframes/SKILL.md`; она адаптирует официальный workflow и запрещает отключённый таймлайн, wall-clock анимации и несанкционированные облачные функции. В `.agents/skills/` также установлены девять официальных навыков HyperFrames с исходника `heygen-com/hyperframes` на `v0.10.43`: `hyperframes`, `hyperframes-cli`, `hyperframes-registry`, `media-use`, `figma`, `slideshow`, `remotion-to-hyperframes`, `reverse-any-video` и `style-sampling`. `.agents/.skill-lock.json` хранит источник, тег и контрольные хеши установленных файлов.

Чтобы обновить набор именно в этом репозитории, запустите из корня проекта:

```powershell
npx skills@1.5.13 add https://github.com/heygen-com/hyperframes#v0.10.43 --skill hyperframes --skill hyperframes-cli --skill hyperframes-registry --skill media-use --skill figma --skill slideshow --skill remotion-to-hyperframes --skill reverse-any-video --skill style-sampling --agent universal --copy --full-depth --yes
```

В команде намеренно нет `--global`, поэтому навыки остаются в `.agents/skills/` проекта. Обычный `npx hyperframes skills update` upstream устанавливает в настроенные папки агента и может менять навыки для других проектов. `python fabric.py skills` показывает локальные копии; `python fabric.py skills --check-upstream` проверяет актуальность через сеть.

## Примеры запросов агенту

- «Сделай рекламный ролик моего магазина в Stories, добавь премиальную анимацию товара и CTA».
- «Изучи этот локальный видео-референс и подготовь отдельный ролик для моего бренда; исходник оставь нетронутым».
- «Смонтируй видео, добавь движение камеры, субтитры из озвучки и анимированные вставки HyperFrames».
- «Создай демонстрацию сайта с анимированным интерфейсом и официальным блоком data-chart».
- «Поменяй текст во второй сцене и возьми остальные готовые сцены из кэша».
- «Собери 3D-карусель продукта из восьми лицензированных изображений для форматов 16:9 и 9:16».

## Известные границы

- Установщик пропускает HyperFrames при Node ниже 22.19 и выводит инструкцию по установке Node.js LTS; Remotion продолжает работать.
- `python fabric.py browser ensure` устанавливает закреплённый headless shell; после установки он имеет приоритет над системным Chrome/Edge. Если загрузка недоступна, adapter пробует найденный системный браузер.
- `python fabric.py browser check` отдельно проверяет запуск, WebGL, факт аппаратного ускорения, реальный HyperFrames WebM захват, движение и декодируемый alpha. Проверка кэшируется по версиям браузера/движка и GPU-конфигурации, повторяется после изменения входов или соответствующего сбоя.
- Изоляция сверена по установленному `runtime/hyperframes/node_modules/hyperframes/dist/chunk-H5HTGMXP.js`: `launchBrowser()` передаёт отдельный `userDataDir` в Puppeteer для ограниченного сетевого профиля, а без него `puppeteer-core/lib/puppeteer/node/ChromeLauncher.js` создаёт временный каталог через `mkdtemp()`. Оба профиля уникальны для каждого запуска браузера; Chrome хранит GPU cache в своём user-data профиле. HyperFrames render worker отключает browser pooling для параллельных workers, которым нужны отдельные браузеры. Наш адаптер дополнительно даёт каждому процессу HyperFrames приватные `TEMP/TMP/TMPDIR`, а его watchdog завершает только дерево этого процесса. Общие файлы установки и конфигурации GPU не являются профилями Chrome; фабрика запускает capture с явным GPU-режимом.
- На Windows после однократной авторизованной настройки пользовательской задачи `scripts/install_render_runner.ps1` отправляйте рендеры из Codex/OpenCode командами `python fabric.py runner submit --project workspace/projects/<id>`. Runner сам запускает только фиксированную команду `fabric.py render` для валидированного frame-based проекта. Он не принимает команды ОС. Используйте `runner status --id <id>`, `cancel`, `resume`, `logs` и `result`. Установка Scheduled Task требует явного разрешения пользователя; каждый отдельный запуск PowerShell не нужен.
- Официальный registry и захват URL требуют доступа к интернету; рендер локальных проектов выполняется на компьютере.
- Для пользовательских полностью офлайн-проектов держите GSAP, шрифты и медиа в папке самого проекта; setup локализует GSAP demos, но не копирует неизвестные шрифты пользователя.
- Полноэкранная Remotion-сцена в новом таймлайне должна ссылаться на композицию, зарегистрированную в настроенном `runtime/remotion/src/Root.tsx`. Voiceover jobs продолжают использовать прежний Remotion workflow.
- Пресеты доступны в `config/creative-presets.json`. Передавайте метрики сцены в `creative_metrics.camera`, `creative_metrics.graphics` и `sfx_events`. Например:

```json
{
  "creative_preset": "interior_premium",
  "scenes": [{
    "id": "room",
    "duration_frames": 150,
    "composition": "scenes/room.html",
    "creative_metrics": {
      "camera": {"max_zoom": 1.04, "max_speed": 0.02, "max_acceleration": 0.04,
                  "animation_types": ["linear"], "photo": true, "spring": false, "controllers": 1},
      "graphics": {"text": [{"id": "headline", "kind": "headline", "font_px": 88,
                               "x": 0.1, "y": 0.2, "width": 0.8, "height": 0.12}]}
    }
  }]
}
```

`max_speed` означает нормированную скорость перемещения камеры относительно высоты кадра в секунду и скорость zoom factor в секунду; `max_acceleration` использует те же нормированные единицы в секунду². Координаты и размеры текста указываются долями кадра. Для SFX в `audio_tracks` с `role: "sfx"` задайте `category`; итоговый true peak исходника с учётом gain появится в `.fabric/quality-report.json`.

Guardrails проверяют только явно заявленные метрики и статические маркеры текста в доступном HTML. Они не доказывают поведение произвольного JavaScript/React. В quality report OCR-наложения и движение камеры HTML остаются `not_measured`, если их не проверил отдельный визуальный анализ.
- Старые voiceover jobs по умолчанию остаются на Remotion. Гибридный движок выбирается через frame-based проект; автоматический перевод старого `job.json` в универсальный timeline ещё не реализован.
- Автоматический выбор референсной стилистики и достоверный аудит каждого текста/лица остаются задачей агента после просмотра измеренных кадров. Не создаются выдуманные аудиоэффекты, captions или результаты QC.

### Результат проверки этой рабочей копии — 14.12.2026

Node.js 24.11.1, HyperFrames 0.10.43 и системный Chrome обнаружены. В предыдущей проверке в изолированной среде Codex официальный capture останавливался на GPU probe, а `browser ensure` не скачал managed shell из-за ограничения сети. Итоговый MP4 тогда не был создан. Новая staged диагностика и пользовательский render runner подготовлены; production capture и runner Task Scheduler ещё требуют проверки в обычном user session. До неё не считать full hybrid workflow подтверждённым. В гибридном демо ранее проверен FFprobe трёхсекундный Remotion сегмент (H.264, 1080×1920, 30 FPS, 90 кадров); это не подтверждает запуск HyperFrames capture.

