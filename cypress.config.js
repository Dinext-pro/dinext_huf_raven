const path = require("node:path");
const { fixtureProcess } = require("./cypress/fixture_process.cjs");

module.exports = {
    video: false,
    watchForFileChanges: false,
    includeShadowDom: true,
    defaultCommandTimeout: 60000,
    requestTimeout: 120000,
    responseTimeout: 120000,
    pageLoadTimeout: 120000,
    taskTimeout: 650000,
    viewportWidth: 1440,
    viewportHeight: 960,
    e2e: {
        specPattern: "cypress/integration/**/*.js",
        setupNodeEvents(on, config) {
            const base = new URL(config.baseUrl || "http://localhost:8000");
            if (base.origin !== "http://localhost:8000") {
                throw new Error("The assistant acceptance suite requires http://localhost:8000.");
            }
            const corporate = process.env.DINEXT_RAVEN_CORPORATE === "1";
            config.baseUrl = base.origin;
            config.env = {
                ...config.env,
                corporate,
                dms: process.env.DINEXT_RAVEN_DMS === "1",
                dmsSettings: process.env.DINEXT_RAVEN_DMS_SETTINGS === "1",
                corporateChatOnly: corporate && process.env.DINEXT_RAVEN_CORPORATE_CHAT_ONLY === "1",
            };
            let fixture;
            let closing = Promise.resolve();
            const bench = process.env.DINEXT_AI_BENCH || path.resolve(__dirname, "../..");
            on("task", {
                assistantProgress(message) {
                    const safe = String(message).replace(/\S+@example\.invalid/gi, "[employee]")
                        .replace(/\b[\da-f]{20,}\b/gi, "[fixture]");
                    console.log("Raven QA:", safe.slice(0, 300));
                    return null;
                },
                async assistantFixture(options) {
                    await closing;
                    if (!fixture) fixture = fixtureProcess(bench, options?.language);
                    return fixture.request({ command: "fixture" });
                },
                assistantLogin(index) {
                    return fixture.request({ command: "login", index });
                },
                assistantReceipt(request) {
                    return fixture.request({ ...request, command: "receipt" });
                },
                assistantActionStatus(action) {
                    return fixture.request({ command: "actionStatus", action });
                },
                assistantTaskSubject() {
                    return fixture.request({ command: "taskSubject" });
                },
                assistantRaceTaskSubject() {
                    return fixture.request({ command: "raceTaskSubject" });
                },
                assistantDeleteTaskExists() {
                    return fixture.request({ command: "deleteTaskExists" });
                },
            });
            const closeFixture = () => {
                if (fixture) {
                    const active = fixture;
                    fixture = undefined;
                    closing = closing.then(() => active.close());
                }
                return closing;
            };
            on("before:spec", closeFixture);
            const expectedTests = new Map([
                ["raven_assistant.js", 5],
                ["raven_ai_threads.js", 2],
                ["raven_dms.js", config.env.dms ? 1 : 0],
                ["dms_settings.js", config.env.dmsSettings ? 2 : 0],
                ["raven_corporate.js", corporate ? (config.env.ravenErpCase ? 1 : 5) : 0],
                ["raven_dictation.js", corporate && !config.env.corporateChatOnly ? 2 : 0],
            ]);
            let requiredSpecs = new Map();
            on("before:run", ({ specs = [] }) => {
                requiredSpecs = new Map(specs.map(({ name }) => [name, expectedTests.get(name)])
                    .filter(([, expected]) => expected > 0));
            });
            on("after:run", async (results) => {
                await closeFixture();
                const completed = new Map(results?.runs?.map(({ spec, stats }) => [spec.name, stats]));
                for (const [name, expected] of requiredSpecs) {
                    const stats = completed.get(name);
                    if (stats?.tests !== expected || stats.passes !== expected || stats.pending || stats.skipped) {
                        throw new Error(`Raven acceptance required ${expected} passing tests in ${name}; got ${stats?.passes ?? 0}.`);
                    }
                }
            });
            return config;
        },
    },
};
