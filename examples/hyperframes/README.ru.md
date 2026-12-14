# Демонстрационные проекты HyperFrames

Проекты используют формат и локальный рендерер официального HyperFrames CLI. Они не обращаются к облачным сервисам во время рендера. Отдельные блоки каталога могут включать внешние демонстрационные изображения и иметь собственные условия использования.

Перед запуском установите зависимости: `.\setup.ps1`. Для рендера нужен Node.js 22.19+, FFmpeg/FFprobe и установленный локальный CLI HyperFrames.

## Motion Graphics

```powershell
python fabric.py render --project examples/hyperframes/motion-demo
python fabric.py preview --project examples/hyperframes/motion-demo
```

Вертикальная композиция 1080×1920, 30 fps, 10 секунд: анимированный знак, заголовок, три карточки и CTA. Тайминг GSAP привязан к кадрам HyperFrames.

## Hybrid

```powershell
python fabric.py render --project examples/hyperframes/hybrid-demo
python fabric.py preview --project examples/hyperframes/hybrid-demo
```

Таймлайн использует композицию `ReelKit` из установленного Remotion-проекта, отдельную HTML-сцену HyperFrames и WebM alpha overlay, затем собирает MP4 через FFmpeg. Встроенная сцена Remotion использует нейтральные значения ReelKit. Чтобы добавить звук, положите аудио в проект и укажите его в `audio_tracks`.

Кэш каждого клипа хранится в `.fabric/cache/scenes/`. Для принудительного пересчёта конкретной сцены передайте `--scene <id>`; остальные актуальные сцены берутся из кэша. Финальное видео сохраняется в `output/final.mp4`.

Компоненты HyperFrames ищите в живом официальном каталоге: `python fabric.py effects --query chart` или `python fabric.py effects --category transitions`. Добавить выбранный блок можно командой `python fabric.py effects --add <registry-id> --project <folder>`.

## Официальные компоненты

`catalog-demo` использует установленные через официальный registry блоки `chromatic-radial-split`, `carousel-orbit-1` и `data-chart`. В карусели сохранены исходные примеры обложек из registry; перед клиентским роликом замените их на материалы с лицензией клиента и соблюдайте условия конкретного блока.

```powershell
python fabric.py render --project examples/hyperframes/catalog-demo
```

