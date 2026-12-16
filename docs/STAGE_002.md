# Stage 002 — Inkling 2 Mini и форматы для локального инференса

Офлайн-подготовка. Проверены карточки, списки файлов HF и конфигурация
спекулятора. Веса не скачивались, инференс не проводился. Размеры ниже —
десятичные GB на диске, не потребление Unified Memory.

|Проверка|Репозиторий и ревизия|Назначение и ограничения|
|---|---|---|
|`zun plan mini`|[thinkingmachines/Inkling-2-Mini](https://huggingface.co/thinkingmachines/Inkling-2-Mini/tree/5703cc202c340ac1bfcaa761345d5fd4cfc1d21c)|Чат, текст и изображения. Основной HF shard 19,526 GB, отдельно `mtp.safetensors` 0,636 GB. Требуется экспорт в Uzu.|
|`zun plan base`|[thinkingmachines/Inkling-2-Mini-Base](https://huggingface.co/thinkingmachines/Inkling-2-Mini-Base/tree/b733a3f3232b24bf3f8015d80ca16705d972d40a)|Предобученная модель 19,526 GB. Отдельного MTP-файла нет. Для экспериментов с raw completion и дообучением; чат-метрики Mini не переносить. Нужен отдельный экспорт.|
|`zun plan`|[trymirai/Inkling-2-Mini-M](https://huggingface.co/trymirai/Inkling-2-Mini-M/tree/24a59330a7ca7a67bd88d061a6f1e48f4209c387)|Квант Mini, не Base. Смешанные NVFP4/INT4, attention INT8. Target 14,966 GB, tokenizer 26,18 MB, draft отдельно 86,32 MB. Кандидат для проверки на Uzu без draft.|
|`zun plan strata`|[strata-engine/Qwen4-35B-A3B-Strata](https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata/tree/7075570aadec5c33168c9295521d032bc2b83c48)|Другой контейнер и runtime. Compact 11,489 GB плюс обязательная таблица PLE-Q4 11,520 GB ≈23,01 GB до прочих файлов. Compact-v3 отличается по размеру. Загрузчика `.strata` в этом Uzu нет.|

[Mirai-S](https://huggingface.co/trymirai/Inkling-2-Mini-S/tree/2bbddb117a5fbea8d190711ed37cf3925142d8d9)
в проверенной ревизии содержит только README и `.gitattributes`; готовых весов не найдено.

## Почему Mini — не маленькая модель

Inkling — looped MoE с 26,4 млрд параметров. Из 24 слоёв средние 12
выполняются трижды: 48 применений слоёв на токен. 3,4 млрд активных
параметров на один проход, эквивалент 5,4 млрд с повторами. У исходников
смешанные NVFP4 и MXFP8. `Inkling2LoopForConditionalGeneration` и один
индексированный HF shard не совпадают со схемой `LanguageModelConfig`
и деревом параметров Uzu. Простое переименование не конвертирует модель.

## Что проверяет ZUN

`zun plan` читает только метаданные файлов и локальный `config.json` в
`$ZUN_MODELS/Inkling-2-Mini-M` (по умолчанию `~/Models/Inkling-2-Mini-M`).
Проверяет `LanguageModelConfig`, `ChatCodecConfig` и порядок слоёв из
[config.json](https://huggingface.co/trymirai/Inkling-2-Mini-M/blob/24a59330a7ca7a67bd88d061a6f1e48f4209c387/config.json):
0–5, три прохода 6–17, затем 18–23. Также проверяет размер основного файла для указанной ревизии,
наличие токенизатора и доступность `ZUN_ENGINE` или `mirai`. Оригинальные
репозитории можно указать полным HF ID. `PREFLIGHT_OK` не гарантирует
работоспособности. Исходные форматы помечены `BLOCKED` до появления импорта.

В `crates/uzu-engine/src/encodable_block/transformer.rs` есть `LayerSchedule`
с `layer_order`. Hanashi имеет шаблон `inkling-2-mini`. Однако `speculator/config.json`
Mirai-M указывает `DFlareSpeculatorConfig` (block size 8), а
`crates/uzu-engine/src/speculators/dflash_tfm.rs` на `ece22497` обрабатывает
DFlare через `todo!`. Поэтому для каталога **с точным именем `Inkling-2-Mini-M`**
`run` и `bench` передают процессу `UZU_TFM_SHAPE=null`: resolve выходит до
загрузки draft. Это не подмена DFlare на DFlash и не использование MTP.

## Локальная модификация Mini-M

`scripts/inkling_adapter.py` работает офлайн с NumPy, без импорта кода из репозиториев
моделей. Источники в `~/Models`: `Inkling-2-Mini-M` указанной выше ревизии и
[Inkling-2-Mini-Uncensored-LoRA](https://huggingface.co/OpenUncensored/Inkling-2-Mini-Uncensored-LoRA/tree/b328f8112173024d0f097aba1ea09e5f475ca7f9).
Без аргументов выполняется численная проверка, с `--build` — создание отдельного
APFS-клона `Inkling-2-Mini-Uncensored-ZUN_q4`. Суффикс `ZUN_q4` обозначает нашу
сборку со смешанной точностью NVFP4 + INT4 и INT8 для attention. Существующий каталог не заменяется.

LoRA ранга 2 переносится из `attn.wo_ud` в `mixer.body.out_projection` физических
слоёв 4–23. Адаптер уже учитывает повторение слоёв 6–17. Проверяется соответствие
`QᵀW` и `A` в базисе Hadamard-32, затем компенсируется округление INT8 при сохранении
BF16-масштабов. Публикация локального каталога выполняется после сравнения всех
нецелевых байтов и контрольных сумм изменённых матриц. DFlare остаётся только в
оригинальном каталоге. Численная проверка не измеряет качество ответов.

`zun plan inkling-uncensored` проверяет метаданные и кодек Hanashi без запуска движка.
Для обеих Mini-M расчёт KV учитывает 48 отдельных состояний: 40 окон по 1024 и
8 полноконтекстных, плюс 4096 позиций суффикса на каждый шаг. Бюджет включает
веса, KV и условные 3 ГиБ запаса, не гарантирует размещение в памяти.

## Блокировка первого запуска на ZUN 0.0.1-dev

При создании сессии слой 0 получил QKVG `[8600, 2304]` вместо ожидаемых
`[8192, 2304]`. Стандартный расчёт `(24 + 2 × 8 + 24) × 128` не учитывает
stacked projection. У 20 слоёв `stacked_query_first` (8600 строк), у четырёх
`grouped_with_conv_taps` (6552 строки) с log scaling. Оба механизма отсутствовали
в `Attention::from_parts` базовой версии.

## Экспериментальный путь Inkling v1

Перенесены ядра и тесты из [trymirai/uzu, stacked-projections](https://github.com/trymirai/uzu/commit/aa7a9d66b62bd6e2581a2a70ca6a6f881c39960c).
В ZUN преобразования Hadamard для раздельных Q, K, V выполняются внутри
каждой линейной проекции. K и V имеют по 1056 строк: 1024 канала и 32
динамических коэффициента. История четырёх свёрток учитывается на каждом
из 48 шагов. `plan` проверяет заголовок safetensors и маркер новой сборки.
`zun start inkling --eco` задаёт 4096 позиций вместе с ответом: у полных
слоёв нет RoPE, из которого можно вывести границу KV. Без DFlare и повторного
использования префикса: история свёрток обновляется для целого блока.

## Следующая проверка после разрешения

Для проверки looped MoE и шаблона нужен экспорт именно Mini-M:
около 15 GB для target, config и tokenizer. Проверить сначала 1K, затем 4K,
по пять повторов, без draft. Измерить длину шаблона на двух калибровочных
строках, сверять каждый `usage.prompt_tokens`; учитывать ранний EOS.
Отдельно оценить число физических и логических шагов, footprint и TTFT.
Base требует другой задачи — продолжения текста, а не инструкций.
Strata интересна разделением таблиц и весов: сравнить стоимость доступа
к PLE с `embedding_table_disk.rs` Uzu по профилям чтения, не добавляя backend.
