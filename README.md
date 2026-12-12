[Русский](README.ru.md)

<!-- dinext-presentation:start -->
<p align="center">
  <a href="https://dinext.pro"><img src="docs/assets/readme/dinext-logo.png" alt="Dinext" width="128"></a>
</p>
<h1 align="center">Dinext Huf Raven</h1>

<hr>

<p align="center">Ask about ERP records and confirm business actions in Raven. Huf runs the assistant with the employee's Frappe permissions.</p>

<p align="center">
  <img src="docs/assets/readme/overview.png" alt="Raven on the Dinext demo site, with fictional participants." width="960">
</p>
<p align="center"><sub>Raven on the Dinext demo site, with fictional participants.</sub></p>

<p align="center">
  <a href="https://dinext.pro">Website</a> · <a href="https://docs.dinext.ru">Documentation</a>
</p>
<!-- dinext-presentation:end -->

## Task

Bring the business tools previously used through Frappe Assistant Core (FAC) into the Raven conversations where Dinext employees work. [Raven](https://github.com/frappe/raven) handles messages, channels and threads. The [Dinext Huf fork](https://github.com/Dinext-pro/huf) handles model configuration, agent runs and conversation history. This app connects them and defines the Dinext tools, permission checks and decisions.

## Use the assistant

Mention the bot in a channel or send it a direct message. Use Raven **Reply** on the bot’s response or open a thread under the request or response. A thread accepts follow-ups without another mention. The bot answers in the same conversation. Huf keeps each employee’s history separate across conversations.

The card shows the original, permission-checked ERP values and available files alongside the model’s response. Opening the card or downloading a file checks the reader’s current permissions. Search, quotes and notifications contain only the card title. The requester selects **Confirm** or **Decline** on a proposal. Before applying it, the worker checks the requester’s permissions and the document version. Earlier proposals with DM commands remain valid in their original DM until expiry.

The microphone adds a transcript to the original draft, preserving typed text and mentions. Edit it before pressing **Send**. Enable dictation in **Dinext AI Settings** and select the speech model on the Huf agent. An optional **Dictation Agent** can supply a different model. Raven passes the language from the employee Frappe profile to the speech model. Select Russian for Russian dictation. Text chat remains available during a speech-provider outage.

To use the Desk widget, turn on **Show Raven on Desk** in **Raven Settings** and give the employee the **Raven User** role. Open the Raven button on Desk.

## Answering questions about DMS documents

Assign the **App Provided** tool `dinext_search_dms` to selected Huf agents. In **Dinext AI Settings → Document Search** you can restrict each agent to a company, category or folder including its subfolders. A document must match every condition in at least one row for that agent. Without rows, the agent can search all effective revisions the employee can read. The adapter uses the existing index and **Document Management Settings**. Local text search handles disabled semantic search and empty results.

Ask in a Raven DM, channel or thread, by text or voice. Paste the Desk link for an exact historical or working revision. The source link under the answer opens the verified revision. Select a model provider authorized to process document excerpts. Viewers need current access to the agent and every source. Removing the tool also hides previous document answers. Ordinary Raven chat works without DMS.

## Install on Frappe 15

Use a WSL bench with Python 3.12, Node.js 22 and Raven 3.2. In the bench `apps` directory, check out Raven, Huf and this integration on `feat/dinext_ai` from Dinext-pro. Use the matching Frappe 15 branch from `Dinext-pro/dinext_platform`. Generated chart and report attachments require Dinext Platform’s managed File extension, which provides `insert_managed_file` and its protected file namespace. The hosted chat and Cypress checks use the published Frappe 15 revision. The WSL chart acceptance covers the managed File extension installed on that bench.

From the bench root, prepare the Huf installation view and install both Python packages.

```sh
env/bin/python apps/dinext_huf_raven/scripts/huf_v15_profile.py apps/huf \
  --constraints env/share/dinext-huf-v15/constraints.txt
env/bin/pip install -c env/share/dinext-huf-v15/constraints.txt \
  -e env/share/dinext-huf-v15 -e apps/dinext_huf_raven
```

The Huf checkout must include the upstream `v1.0.0-beta.11` commit in its Git history. The installation view references that checkout and keeps vector backends optional. The default setup uses Frappe's Redis 4.5 client and leaves the `redis-knowledge` extra disabled. The constraints retain Frappe's dependency requirements and pin LiteLLM 1.83.0, OpenAI 2.30.0 and OpenAI Agents SDK 0.17.2.

On an existing bench where Builder manages LiteLLM 1.83.7, generate the profile with `--use-bench-litellm` and run the same `pip install` command shown above. The profile requires the pinned OpenAI packages and uses the installed LiteLLM.

```sh
env/bin/python apps/dinext_huf_raven/scripts/huf_v15_profile.py apps/huf \
  --use-bench-litellm --constraints env/share/dinext-huf-v15/constraints.txt
```

With Builder's LiteLLM 1.83.7, `pip check` can report its Click 8.1.8 requirement alongside Frappe's Click 8.4 requirement.

Add `huf` and `dinext_huf_raven` once to `sites/apps.txt`, then clear the cache before installing them. Run the migration and build the assets after installation. Build the Huf management interface with its lockfile. Install Tesseract with `eng` and `rus` on the worker's PATH if employees need OCR.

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

Restart the bench web, queue and scheduler processes after adding the Python packages to an already running bench. Keep the long and default queues and the scheduler running. An administrator configures a chat-enabled agent and AI Model in Huf and selects **Enabled** in **Dinext AI Settings**. The adapter creates a Raven bot for each eligible agent. Grant Huf's `agent.use` capability to the employees who will use the bot. The `users` argument limits a new agent to the given accounts. When omitted, the agent uses the `Huf User` role. The app starts with routing disabled.

```sh
bench --site localhost execute dinext_huf_raven.setup.provision \
  --kwargs '{"agent":"Dinext-Raven","model":"MODEL_ID","users":["employee@example.invalid"]}'
```

For Yandex AI Studio, run `scripts/configure_yandex.py` with the bench Python, the selected `--cloud-id`, `--folder-id` and `--site localhost`. The configured YC profile needs permission to manage the folder's service accounts, role bindings and API keys. The script scopes the account to `ai.languageModels.user` in the folder, creates a language-model API key and stores it in the Huf password field. It registers the model as `openai/gpt://<folder>/<model>` for the OpenAI-compatible API. The default model path is `yandexgpt/latest`. [Yandex Cloud model configuration](https://yandex.cloud/en/docs/tutorials/serverless/create-ai-agent-function)

For Yandex SpeechKit, configure a separate Huf AI Provider with the base URL `https://stt.api.cloud.yandex.net` and a key scoped to `yc.ai.speechkitStt.execute`. The service account needs the folder role `ai.speechkit-stt.user`. Set the site option `yandex_speechkit_folder_id`, register AI Model `yandex-speechkit/general` under this provider and select it in the agent STT Model field. Clients using another supported provider can select their model there.

Select **Dictation Agent** in **Dinext AI Settings**. An addressed voice question uses the recipient's speech model when configured. If the dictation agent has no active bot, select a **Transcript Author**. Set DMS search restrictions in **Document Management Settings**. You can add multiple rows for one agent. A document must match all specified fields in at least one row.

## FAC capabilities

| Need | Raven and Huf |
| --- | --- |
| Discover records and metadata | DocType and field discovery, document lists and reads, global and DocType search, link lookups |
| Change an ERP record | Create, update, delete, submit, cancel and apply workflow transitions after confirmation in the original conversation |
| Find approvals and run reports | Current user's pending workflow actions, report filters and runs, CSV and XLSX report exports |
| Analyze business data | Bounded SQL queries and Python DataFrame operations over permission-filtered projections, with the selected record window in the result. PNG charts are available in the permission-checked card |
| Read attachments | Text, CSV and Office documents, PDF text and tables, and image OCR when Tesseract is installed |
| Work with dashboards | Read permitted dashboards and propose persistent Frappe dashboard and chart changes |
| Reuse instructions | Read permitted Huf skills and prompt templates with named substitutions. Register packaged tool handlers in Huf |

## Verify on localhost

The default browser suite uses Huf’s deterministic test provider. Run it separately from the corporate suite because the fixture temporarily selects its own bot and agent.

```sh
bench --site localhost execute dinext_huf_raven.tests.acceptance.run
bench --site localhost run-ui-tests dinext_huf_raven --headless --browser electron
```

The corporate suite uses YandexGPT, SpeechKit and ordinary bench workers on localhost in the QA channel for project `QA-AI-FA85F4EA`. It checks the actual record and restores `TASK-2026-00453`.

```sh
DINEXT_RAVEN_CORPORATE=1 bench --site localhost run-ui-tests dinext_huf_raven --headless --browser electron
```
