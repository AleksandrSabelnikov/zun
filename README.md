# ZUN 0.1.0

Локальный AI-движок для Apple Silicon на базе [Uzu](https://github.com/trymirai/uzu).
[Скачать DMG на GitHub](https://github.com/AleksandrSabelnikov/zun/releases/latest) ·
[Сайт и инструкция](https://aleksandrsabelnikov.github.io/zun/)

Откройте DMG, перенесите ZUN.app в «Программы» и нажмите на лисёнка в строке меню.
Модель выбирается вручную, профиль по умолчанию — Eco. Веса не входят в DMG.
Первый выпуск имеет локальную подпись без нотариального заверения Apple;
macOS может заблокировать его открытие. Обновления устанавливаются вручную.

Цели: быстрый Rust/Metal на Apple Silicon, предсказуемая работа с Unified Memory,
простой запуск без сети, минимум зависимостей. Преимущество проверяем измерениями.

### Панель macOS

Для Apple Silicon, macOS 27+. Нужны Rust stable и nightly, Command Line Tools и Metal Toolchain.
При первой сборке загрузите зависимости командой `cargo +nightly fetch --locked`.
После сборки Metal (`sh scripts/build-zun-metal.sh --build`)
выполните `sh scripts/build-zun-menu.sh`, затем `open target/ZUN.app`.
Только для подписанного выпуска скрипт загружает Sparkle 2.11.0 с проверкой SHA-256. Внутри приложения — CLI
и движок; для проверки весов нужен Python 3.9+. Модели загружаются вручную
из `~/Models/`. [Руководство и список сборок](https://aleksandrsabelnikov.github.io/zun/#models).

`sh scripts/package-zun.sh --preview` создаёт локальный DMG с контрольной суммой.
В этой сборке обновления отключены.

Для GitHub Releases без Apple Developer ID:

```bash
export ZUN_DISTRIBUTION=1 ZUN_BUILD=2
sh scripts/build-zun-metal.sh --build
sh scripts/build-zun-menu.sh
sh scripts/package-zun.sh --github
```
В `target/ZUN-<версия>-<номер>-github/` появятся DMG с локальной подписью,
SHA-256, файлы сайта и Homebrew Cask. У этой сборки нет нотариального заверения,
macOS может заблокировать открытие. Обновления устанавливаются вручную.

Для нотариально заверенного выпуска нужен Developer ID Application, профиль `notarytool` и ключ Sparkle
в Связке ключей (однократно `generate_keys --account io.github.aleksandrsabelnikov.zun`
из проверенного архива Sparkle). Перед сборкой задайте `ZUN_SIGN_IDENTITY`,
`ZUN_NOTARY_PROFILE`, `ZUN_VERSION` (например, `0.1.0`) и возрастающий `ZUN_BUILD`.
После сборки панели `sh scripts/package-zun.sh --release` отправляет DMG в Apple
для нотариального заверения и готовит `target/ZUN-<версия>-<номер>/`.
Исходники хранятся на GitHub, а установщики распространяются через GitHub Releases.
Кнопка «Скачать на GitHub» открывает страницу последнего стабильного релиза.
Для публикации выберите GitHub Actions в Settings → Pages, приложите DMG и `.sha256`
к GitHub Release `v<версия>`. Для сборки со Sparkle также приложите подписанный
`site/appcast.xml` без изменений. После публикации стабильного релиза сценарий
`ZUN website` сверит SHA-256 и развернёт сайт на Pages. Его можно запустить вручную
для последнего стабильного релиза. Команда Homebrew отображается после добавления
соответствующего `Casks/zun.rb` в основную ветку репозитория.

### Первая модель: Inkling для ZUN

Если `~/Models/Inkling-2-Mini-Uncensored-ZUN_q4` уже есть, переходите к проверке
`zun start inkling --eco --dry-run`. Для новой установки из исходников нужны
APFS, Python с NumPy и место для исходных весов (около 14 ГиБ) и изменений в клоне.
Из корня проекта:

```bash
python3 -I scripts/inkling_fetch.py zun-base
python3 -I scripts/inkling_fetch.py adapter
python3 -I scripts/inkling_adapter.py --build
```

Скрипты проверяют контрольные суммы и используют существующие файлы.
`zun-base` пропускает DFlare. Сборка применяет LoRA к 20 матрицам attention
в отдельном APFS-клоне и добавляет `encoding.json`. Исходные веса сохраняются.
Источники: [Inkling-2-Mini-M](https://huggingface.co/trymirai/Inkling-2-Mini-M/tree/24a59330a7ca7a67bd88d061a6f1e48f4209c387)
и [Uncensored LoRA](https://huggingface.co/OpenUncensored/Inkling-2-Mini-Uncensored-LoRA/tree/b328f8112173024d0f097aba1ea09e5f475ca7f9)
с лицензией Apache-2.0.

### CLI

```bash
mkdir -p target/release
rustc +stable --edition 2024 -O zun.rs -o target/release/zun
export PATH="$PWD/target/release:$HOME/.local/bin:$PATH"
zun --version
zun --help
zun doctor
zun ls
zun plan
```

`zun plan` проверяет профиль Inkling‑2‑Mini‑M **без запуска движка и без загрузки модели**.
`zun plan mini`, `zun plan base`, `zun plan strata` показывают ограничения исходных форматов.
Проверяются файлы, размер весов, тип конфигурации и доступность исполняемого CLI.
`BLOCKED` (код 1) перечисляет недостающие условия. `PREFLIGHT_OK` подтверждает
только предварительные проверки. Подробнее: [Stage 002](docs/STAGE_002.md).

Отдельные команды инференса для последующего запуска:

```bash
MODEL=Inkling-2-Mini-M
zun run "$MODEL" --message 'Назови столицу Италии' --reasoning-effort disabled
zun bench "$MODEL" --output trial.jsonl --repeats 5
```

Для инференса нужен `mirai` 0.7.14 в PATH либо `ZUN_ENGINE` с путём к
`target/release/cli`. Для bench нужен Python 3 на macOS; скрипт встроен в бинарник.
`ZUN_MODELS` меняет каталог `~/Models`. `ls` проверяет структуру, совместимость подтверждает запуск.
`zun run MODEL --server 8000` запускает сервер на `127.0.0.1` с prefix cache.
Для независимых запросов есть `--no-prefix-cache`; в `bench` он обязателен и передаётся автоматически.
`zun plan quiet` проверяет метаданные локальной Qwen4 Uncensored Mirai-M и DFlash без запуска.
Показывает оценку памяти для 4K–128K. `zun power` читает разовый снимок мощности
всего ноутбука в ваттах и уровня давления памяти (1 — норма, `null` — нет данных).
`sh scripts/build-zun-metal.sh --prepare` выводит инструкцию без установки компонентов.
`sh scripts/build-zun-metal.sh --check` проверяет SDK, компилирует и линкует
небольшую библиотеку Metal 4.1 без исполнения на GPU. Поддерживаются Command
Line Tools 27+ с отдельным Apple Metal Toolchain. Скрипт ищет его в
`~/.local/opt/zun-metal-27C47/Metal.xctoolchain` или в `ZUN_METAL_TOOLCHAIN`;
если отдельного комплекта нет, используется стандартный `xcrun`.
С `--build` после проверки выполняется офлайн-сборка `target/zun-metal/release/cli`
в один поток Cargo, без запуска собранного движка.

### Управляемый сервер ZUN

`zun ls` показывает установленные модели и незавершённые загрузки.
`zun start inkling --quiet --dry-run` и `zun start qwen4 --eco --dry-run` проверяют
файлы, память и наличие `target/zun-metal/release/cli` без инференса. Без `--dry-run`
команда вручную запускает выбранную Uncensored-сборку в текущем терминале на
`127.0.0.1:8003`. По умолчанию `--quiet`, также доступны `--eco` и `--performance`.
Для `start` используется только собственная сборка рядом с `target/release/zun`.
В другом терминале `zun status` показывает состояние и телеметрию, `zun stop`
запрашивает остановку. Управление идёт через приватный Unix-сокет, без поиска PID.
`stopping` означает начало остановки; дождитесь завершения процесса в первом терминале.

Экспериментальный `--server --quiet` требует пересобранного `ZUN_ENGINE` с `--zun-quiet`;
по умолчанию порт 8003. [Пороги и ограничения Quiet](docs/ARCHITECTURE.md#quiet).
Benchmark запускает свой экземпляр: сначала освободите память занятую другими моделями.
Inkling-2-Mini-M и LFM2 используют 1K и 4K с калибровкой шаблона. Для остальных моделей действует
исторический профиль Qwen4 из Stage 001.

## Основа и лицензия

На базе [Uzu](https://github.com/trymirai/uzu/tree/ece2249704aefd1297153427d37bf610fdfeb781). MIT, Copyright (c) 2025 Mirai Tech Inc. См. [LICENSE](LICENSE).
