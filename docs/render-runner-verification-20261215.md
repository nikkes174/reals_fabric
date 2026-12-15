# Проверка локального Render Runner — 15.12.2026

Установлена задача Windows Task Scheduler `RealsFabricLocalRenderRunner`: пользователь pride, RunLevel Limited, LogonType Interactive. Установка выполнена через разрешённый запуск вне песочницы после явного согласия пользователя. Отправка следующих заданий выполняется из агента через `fabric.py runner submit`; ручной PowerShell не требуется.

Интеграционный проект: `workspace/jobs/reals-fabric-stability-20261215/project/`. Пользовательские видео не изменялись.

## Фактические результаты

- Job `a976ce1a-ec0c-4ae4-a55c-71999d85a4f2`: completed; готовый `output/stability-smoke.mp4`, 1080×1920, 30 FPS, 3 секунды, H.264/AAC.
- Source PNG, Remotion ReelKit, HyperFrames full frame и HyperFrames VP9 alpha-overlay собраны одним hybrid assembler. Alpha проверен декодером libvpx-vp9; проверка не ослаблялась.
- WebGL: ANGLE / NVIDIA GTX 1060 6GB / D3D11; официальный журнал HyperFrames подтверждает hardware GPU capture.
- Job `cdc075f6-648b-47d3-b008-6b0679ce360c` отменён во время overlay через runner cancel. Resume job `7b9210f6-0746-4a7a-86a9-17427e672ddd` использовал три готовые сцены и завершился успешно.
- Job `570a8a26-37f9-452b-a95f-2c87c6de5d63` использовал все четыре сцены из кэша и завершился успешно.
- Реальные ранние ошибки lint и diagnostic capture сохранены в runner logs; resume после failed также проверен.
- Контактный лист итогового исправленного проекта просмотрен: служебный текст удалён, пересечение галочки с заголовком исправлено. Это осмотр выбранных кадров; оценка всей анимации и слуховая проверка не выполнялись.
- QC: формат passed, clipping passed, sync test event delta 0 frames. Тестовый звук — тихие синусоидальные сигналы, LUFS review ожидаем; это не дикторская запись.
- Автоматические OCR, размеры цифр и произвольная камера не измерялись; статус not_measured сохранён.

## Исправленные блокирующие дефекты

Публикация STATE до QUEUE; сохранение принятого задания при ошибке уведомления; восстановление по runner job ID, attempt ID, времени, timeline SHA256 и output SHA256; уведомление живого daemon без недоступного sandbox schtasks. Remotion получает явный диапазон кадров. Для HyperFrames исправлены минимальный диагностический viewport, недопустимое private-имя временного HTML и нестабильный fingerprint из истории рендеров/Windows chrome --version. Экспериментальные fast capture и streaming encode отключены на Windows штатными параметрами CLI после зависания.

## Проверки

Связанный прогон: 44 passed, 9 subtests passed; один устаревший mock, не создававший выходной файл, исправлен и отдельно passed. Последний runner/stability прогон: 11 passed. git diff --check passed. Полный CI повторно не запускался.
