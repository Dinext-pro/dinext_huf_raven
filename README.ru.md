[English](README.md)

<!-- dinext-presentation:start -->
<p align="center">
  <a href="https://dinext.ru"><img src="docs/assets/readme/dinext-logo.png" alt="Dinext" width="128"></a>
</p>
<h1 align="center">Dinext Huf Raven</h1>

<hr>

<p align="center">Запрашивайте данные ERP и подтверждайте операции в Raven. Huf запускает ассистента с правами сотрудника во Frappe.</p>

<p align="center">
  <img src="docs/assets/readme/overview.png" alt="Raven на демосайте Dinext с вымышленными участниками." width="960">
</p>
<p align="center"><sub>Raven на демосайте Dinext с вымышленными участниками.</sub></p>

<p align="center">
  <a href="https://dinext.ru">Сайт</a> · <a href="https://docs.dinext.ru">Документация</a>
</p>
<!-- dinext-presentation:end -->

## Задача

Перенести бизнес-инструменты Frappe Assistant Core (FAC) в Raven, где сотрудники Dinext уже обсуждают работу. [Raven](https://github.com/frappe/raven) отвечает за сообщения, каналы и треды. [Форк Huf в Dinext](https://github.com/Dinext-pro/huf) хранит настройки моделей и историю разговоров и запускает агентов. Это приложение связывает их, предоставляет инструменты Dinext и проверяет доступ и подтверждения.

## Работа с ассистентом

Упомяните бота в канале или напишите ему в личном чате. Чтобы продолжить разговор, нажмите **Ответить** под ответом бота или откройте тред под запросом либо ответом. В треде повторять упоминание не нужно. Бот отвечает там же. Huf хранит историю отдельно для каждого сотрудника и разговора.

В карточке рядом с ответом модели видны проверенные исходные значения полей ERP и доступные файлы. При каждом открытии карточки и скачивании файла приложение проверяет текущие права читателя. В поиск, цитаты и уведомления Raven попадает только заголовок карточки. Инициатор проверяет предложение и нажимает **Подтвердить** или **Отклонить**. Перед записью штатный воркер повторно проверяет его права и версию документа. Предложение с командой, выданное ранее в личном чате, действует там до истечения срока.

Микрофон добавляет расшифровку в исходный черновик и сохраняет введённый текст и упоминания. Черновик можно отредактировать и отправить. В **Dinext AI Settings** включите диктовку и выберите речевую модель в настройках агента Huf. Поле **Dictation Agent** позволяет назначить для речи отдельного агента. Raven передаёт речевой модели язык из профиля сотрудника во Frappe. Для русской диктовки выберите русский язык в профиле. Текстовый чат доступен при отключённой диктовке или сбое речевой модели.

Для виджета Desk включите **Show Raven on Desk** в **Raven Settings** и назначьте сотруднику роль **Raven User**. Виджет открывается кнопкой Raven на Desk.

## Ответы по документам DMS

1. В Huf откройте нужного агента и добавьте в его инструменты `dinext_search_dms` типа **App Provided**. При установке адаптера этот инструмент автоматически никому не назначается.
2. Если нужно ограничить поиск, в **Dinext AI Settings → Поиск по документам DMS** добавьте строку с агентом и выберите компанию, категорию или папку. Все условия строки действуют вместе. Достаточно соответствия одной строке агента. Папка включает подпапки. Без строк агент ищет по всем действующим документам, которые сотрудник может читать в DMS.
3. В личном сообщении, канале или треде спросите о регламенте, договоре или проекте. Можно задать вопрос голосом. Для конкретной рабочей или архивной редакции вставьте прямую ссылку из Desk. Откройте источник под ответом, чтобы проверить редакцию и страницу.

Адаптер использует индекс и настройки **Document Management Settings**. Поиск по тексту работает при отключённом семантическом поиске или пустой выдаче. Модель агента получает фрагменты документов. Выберите провайдера, которому разрешено передавать такие данные. Снятие инструмента у агента закрывает доступ и к ранее выданным карточкам. Общедоступная история Raven хранит нейтральное сообщение. Остальные функции чата доступны и без установленного DMS.

## Установка на Frappe 15

Используйте WSL bench с Python 3.12, Node.js 22 и Raven 3.2. В каталоге `apps` переключите форки Raven и Huf и это приложение на `feat/dinext_ai` из Dinext-pro. Для Frappe 15 используйте ветку `dinext/main/v15` репозитория `Dinext-pro/dinext_platform`. В ней штатное хранилище управляемых файлов защищает скачивание отчётов и диаграмм.

Из корня bench подготовьте профиль установки Huf и установите оба Python-пакета.

```sh
env/bin/python apps/dinext_huf_raven/scripts/huf_v15_profile.py apps/huf \
  --constraints env/share/dinext-huf-v15/constraints.txt
env/bin/pip install -c env/share/dinext-huf-v15/constraints.txt \
  -e env/share/dinext-huf-v15 -e apps/dinext_huf_raven
```

В истории локальной копии Huf должен быть исходный коммит релиза `v1.0.0-beta.11`. Профиль ссылается на эту копию и оставляет векторные хранилища опциональными. По умолчанию используется клиент Redis 4.5 из Frappe, а опция `redis-knowledge` выключена. Файл ограничений сохраняет требования Frappe и фиксирует версии LiteLLM 1.83.0, OpenAI 2.30.0 и OpenAI Agents SDK 0.17.2.

Если в общем bench приложение Builder использует LiteLLM 1.83.7, подготовьте профиль с `--use-bench-litellm` и выполните указанную выше команду `pip install`. В этом режиме профиль использует установленный LiteLLM и требует указанные версии пакетов OpenAI.

```sh
env/bin/python apps/dinext_huf_raven/scripts/huf_v15_profile.py apps/huf \
  --use-bench-litellm --constraints env/share/dinext-huf-v15/constraints.txt
```

С LiteLLM 1.83.7 от Builder команда `pip check` может показать конфликт между требованием LiteLLM к Click 8.1.8 и требованием Frappe к Click 8.4.

Добавьте по одной строке `huf` и `dinext_huf_raven` в `sites/apps.txt`, затем очистите кеш перед установкой. После установки выполните миграцию и сборку ресурсов. Соберите панель администрирования Huf по lockfile. Для OCR добавьте Tesseract с моделями `eng` и `rus` в PATH воркера.

```sh
bench --site localhost clear-cache
bench --site localhost install-app huf
bench --site localhost install-app dinext_huf_raven
(cd apps/huf/frontend && npm ci && npm run build)
bench build --app raven
bench build --app dinext_huf_raven
bench --site localhost migrate
bench --site localhost clear-cache
```

После установки Python-пакетов в работающий bench перезапустите веб-процесс, воркеры и планировщик. Оставьте запущенными очереди long и default и планировщик. Администратор создаёт бота Raven, назначает ему выделенного агента Huf, выбирает AI Model и включает обработку в **Dinext AI Settings**. Сотрудникам требуется разрешение Huf `agent.use`. Аргумент `users` ограничивает доступ к новому агенту указанными учётными записями. Если его опустить, агент будет доступен роли `Huf User`. После установки обработка сообщений выключена.

```sh
bench --site localhost execute dinext_huf_raven.setup.provision \
  --kwargs '{"raven_bot":"Dinext Assistant","agent":"Dinext-Raven","model":"MODEL_ID","users":["employee@example.invalid"]}'
bench --site localhost execute dinext_huf_raven.setup.activate \
  --kwargs '{"raven_bot":"Dinext Assistant","agent":"Dinext-Raven"}'
```

Для Яндекс AI Studio запустите `scripts/configure_yandex.py` через Python из bench и передайте `--cloud-id`, `--folder-id` и `--site localhost`. У настроенного профиля YC должны быть права управления сервисными аккаунтами, ролями и ключами API в выбранном каталоге. Скрипт выдаст сервисному аккаунту роль `ai.languageModels.user` в каталоге, создаст ключ для языковых моделей и сохранит его в защищённом поле Huf. Модель для API с интерфейсом OpenAI регистрируется как `openai/gpt://<folder>/<model>`. По умолчанию используется путь `yandexgpt/latest`. [Настройка модели в Yandex Cloud](https://yandex.cloud/ru/docs/tutorials/serverless/create-ai-agent-function)

Для Яндекс SpeechKit создайте в Huf отдельного AI Provider с базовым URL `https://stt.api.cloud.yandex.net` и ключом с областью `yc.ai.speechkitStt.execute`. Сервисному аккаунту нужна роль `ai.speechkit-stt.user` в выбранном каталоге. Задайте параметр сайта `yandex_speechkit_folder_id`, зарегистрируйте у провайдера AI Model `yandex-speechkit/general` и выберите её в поле STT Model агента. Клиент может выбрать в том же поле модель другого провайдера.

## Возможности FAC

| Задача | Raven и Huf |
| --- | --- |
| Найти документы и их поля | Поиск типов и полей, списки и чтение документов, глобальный поиск, поиск по типу и полям Link |
| Изменить запись ERP | Создание, обновление, удаление, проведение, отмена и переходы workflow после подтверждения в исходном разговоре |
| Найти согласования и запустить отчёт | Действия workflow текущего сотрудника, фильтры и запуск отчётов, экспорт в CSV и XLSX |
| Проанализировать данные | SQL-запросы и операции Python DataFrame над выборкой с учётом прав. Границы выборки указываются в результате. Графики PNG доступны в карточке с проверкой прав |
| Прочитать вложения | Текст, CSV и документы Office, текст и таблицы PDF, распознавание изображений с Tesseract |
| Работать с дашбордами | Просмотр доступных дашбордов и предложения создать или изменить дашборды и диаграммы Frappe |
| Использовать готовые инструкции | Чтение доступных навыков и шаблонов Huf с именованными параметрами, регистрация инструментов приложения в Huf |

## Проверка на localhost

Запускайте команды на основном сайте WSL с установленными форками Raven и Huf. Обычный прогон Cypress использует тестовый провайдер Huf. Корпоративный прогон использует YandexGPT, SpeechKit и штатные воркеры в канале проекта `QA-AI-FA85F4EA`. Тест проверяет и восстанавливает `TASK-2026-00453`. Запускайте прогоны последовательно, поскольку тестовый провайдер использует отдельного бота и агента в настройках сайта.

```sh
bench --site localhost run-tests --app dinext_huf_raven --skip-test-records --skip-before-tests
bench --site localhost run-ui-tests dinext_huf_raven --headless --browser electron
DINEXT_RAVEN_CORPORATE=1 bench --site localhost run-ui-tests dinext_huf_raven --headless --browser electron
```
