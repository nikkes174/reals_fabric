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
python fabric.py website --url https://example.com --project workspace/projects/product-intro
```

`effects` запрашивает живой официальный registry через `hyperframes catalog`; установка проходит через `hyperframes add`. Каталог недоступен без установленного CLI и сетевого доступа к registry. В `examples/hyperframes/catalog-demo` эти команды установили официальные `chromatic-radial-split`, `carousel-orbit-1` и `data-chart`; использованы их оригинальные композиции, а hashes записаны в `hyperframes.lock.json`. Каталоговые блоки и их демонстрационные медиа могут иметь отдельные условия использования. Референсный анализ измеряет метаданные, cuts и events официальным локальным CLI; выводы о стиле и композиции агент делает по кадрам, а не выдумывает автоматически. `website` использует официальный `hyperframes capture` после передачи пользователем URL и сохраняет захват в папке проекта.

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
    {"id":"main","engine":"remotion","kind":"video","composition_id":"ReelKit","props":"reelkit-props.json","duration_frames":210},
    {"id":"logo","engine":"hyperframes","kind":"overlay","composition":"compositions/logo.html","start_frame":240,"duration_frames":60}
  ],
  "audio_tracks": [],
  "output": "output/final.mp4"
}
```

Порядок и длительность задаются целыми кадрами. Полноэкранные видео-сцены должны без пробелов покрывать весь проект. Overlay-сцены используют WebM alpha; обычный H.264 MP4 не поддерживает прозрачность. Общие voiceover/music/SFX перечисляются в `audio_tracks`, чтобы мастерить их один раз. Сборщик не смешивает аудио из отдельных рендеров сцен.

В `assets` перечисляйте все файлы, от которых зависит сцена. Ключ кэша учитывает HTML/props/source, перечисленные assets, параметры сцены, размер/FPS и версию движка. `--scene id` принудительно перерендеривает указанную сцену, а остальные актуальные сцены берутся из `.fabric/cache/scenes/`. Для каждого проекта кэш и отчёт остаются в его каталоге.

Общий voiceover/music/SFX mix задаётся в `audio_tracks`. Для voice-led проекта можно добавить `"audio_master": true`: финальный микс проходит через существующий `master_audio.py` и его two-pass loudness/acceptance checks; мастеринг читает собранное видео и записывает временный файл, а исходный render заменяется только после проверки. Здесь не загружается `sfx.json` (`--no-sfx`), потому что timeline принимает только явно заданные дорожки. Не включайте этот режим для одного только музыкального bed: используйте его для дикторского или уже сбалансированного voice-led mix.

Доступны размеры с чётными шириной/высотой и FPS 24, 25, 30, 50, 60. Исходные материалы должны находиться в каталоге проекта и всегда только читаются. Пропущенные хвосты видеосцен удерживаются последним кадром, а не становятся чёрными. Для нескольких видео FFmpeg один раз нормализует и собирает финальную ленту; одиночный совместимый H.264 файл копируется без повторного кодирования.

## Предпросмотр, эффекты и навыки

Для одной HyperFrames/Remotion композиции используется соответствующий Studio/preview. Hybrid preview собирает итоговый файл локально и открывает его как видео; общего интерактивного таймлайна двух Studio в текущей версии нет. Перед экспортом adapter выполняет официальный `hyperframes lint --json`; рендерер повторяет lint перед захватом. Полный `hyperframes check --json` запускается отдельно для browser, layout, motion и WCAG проверки, так как этот проход использует отдельную Chrome GPU-пробу.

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

- Установщик пропускает HyperFrames при Node ниже 22.19 и не обновляет системный Node автоматически.
- `python fabric.py browser ensure` устанавливает закреплённый headless shell; после установки он имеет приоритет над системным Chrome/Edge. Если загрузка недоступна, adapter пробует найденный системный браузер.
- Официальный registry и захват URL требуют доступа к интернету; рендер локальных проектов выполняется на компьютере.
- Официальные HTML-шаблоны HyperFrames подключают GSAP 3.15.0 с jsDelivr; если нужен полностью офлайн-рендер, композиции должны использовать доступную локальную копию GSAP с соблюдением его лицензии.
- Полноэкранная Remotion-сцена в новом таймлайне должна ссылаться на композицию, зарегистрированную в настроенном `runtime/remotion/src/Root.tsx`. Voiceover jobs продолжают использовать прежний Remotion workflow.
- Hybrid assembler принимает общую аудиодорожку из `audio_tracks`, не переносит аудио каждой сцены отдельно и пока соединяет полноэкранные сцены жёсткими стыками. Сложный переход можно включить в саму HyperFrames композицию.
- Автоматический выбор референсной стилистики и достоверный аудит каждого текста/лица остаются задачей агента после просмотра измеренных кадров. Не создаются выдуманные аудиоэффекты, captions или результаты QC.

