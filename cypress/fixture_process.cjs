const { spawn } = require("node:child_process");
const path = require("node:path");
const readline = require("node:readline");

// Keep fixture creation and cleanup in one local Python context. Closing the
// pipe releases it even if Cypress aborts before its after:run callback.
function fixtureProcess(bench, language, options = {}) {
    const child = spawn(path.join(bench, "env/bin/python"), ["-m", "dinext_huf_raven.tests.acceptance"], {
        cwd: path.join(bench, "sites"),
        env: { ...process.env, ...options, DINEXT_RAVEN_ACCEPTANCE_LANGUAGE: language === "ru" ? "ru" : "en" },
        stdio: ["pipe", "pipe", "inherit"],
    });
    const pending = [];
    const lines = readline.createInterface({ input: child.stdout });
    lines.on("line", (line) => {
        if (!line.startsWith("DINEXT_QA ")) return;
        const response = JSON.parse(line.slice("DINEXT_QA ".length));
        const waiter = pending.shift();
        if (response.error) waiter.reject(new Error(response.error));
        else waiter.resolve(response.result);
    });
    const ended = new Promise((resolve, reject) => {
        const failed = (error) => {
            for (const waiter of pending.splice(0)) waiter.reject(error);
            reject(error);
        };
        child.on("error", failed);
        child.on("exit", (code) => code === 0 ? resolve() : failed(new Error("Local Raven QA fixture exited with " + code)));
    });
    // A setup error can happen before Cypress has called either task.
    ended.catch(() => {});
    return {
        request(message) {
            if (child.exitCode !== null || child.signalCode !== null) return Promise.reject(new Error("Local QA fixture is no longer running."));
            return new Promise((resolve, reject) => {
                pending.push({ resolve, reject });
                child.stdin.write(JSON.stringify(message) + "\n");
            });
        },
        close() {
            child.stdin.end();
            return ended;
        },
    };
}

module.exports = { fixtureProcess };
