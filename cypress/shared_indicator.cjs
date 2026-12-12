// Two independent browser contexts on the real QA site. Run from the adapter root
// with Playwright available on NODE_PATH and the same DMS runtime as localhost.
const { chromium } = require("playwright");
const { fixtureProcess } = require("./fixture_process.cjs");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const bench = process.env.DINEXT_AI_BENCH || path.resolve(__dirname, "../../..");
const out = path.resolve(process.argv[2] || "cypress/videos/shared");
const base = "http://localhost:8000";
const size = { width: 1080, height: 760 };
const input = '[data-raven-editor] .ProseMirror[contenteditable="true"]';

async function observe(browser, account, channel, label) {
    const context = await browser.newContext({ viewport: size, recordVideo: { dir: out, size } });
    await context.addCookies(Object.entries(account.cookies).map(([name, value]) => ({
        name, value, url: base, httpOnly: name === "sid",
    })));
    const page = await context.newPage();
    page.setDefaultTimeout(90000);
    const start = Date.now();
    const phases = [];
    page.on("websocket", ws => {
        ws.on("framereceived", ({payload}) => {
            const match = String(payload).match(/\["ai_event(_clear)?",/);
            if (match) console.log(label, "socket", match[1] ? "clear" : "update");
        });
    });
    await page.exposeFunction("recordPhase", (text) => {
        phases.push(text);
        console.log(label, Date.now() - start, "phase", text);
    });
    await page.goto(base + channel, {waitUntil:"domcontentloaded"});
    await page.locator(input).first().waitFor();
    await page.evaluate(() => {
        let last = "";
        new MutationObserver(() => {
            const current = document.querySelector("form .text-shimmer")?.textContent || "";
            if (last !== current) {
                last = current;
                window.recordPhase(current);
            }
        }).observe(document.body, {subtree:true, childList:true, characterData:true});
    });
    return {context, page, label, start, phases};
}

async function question(first, fixture) {
    const page = first.page;
    const editor = page.locator(input).first();
    await editor.click();
    await page.keyboard.type("@" + fixture.botLabel.split(" ").at(-1), {delay:80});
    await page.locator("button:visible").filter({hasText:fixture.botLabel}).last().click();
    assert.equal(await editor.locator('[data-type="userMention"]').first().getAttribute("data-id"), fixture.bot);
    // Keep the pointer off the mention so the profile popover cannot mask the status in the recording.
    await page.mouse.move(2, 2);
    await page.keyboard.insertText(" " + fixture.question);
    const sent = page.waitForResponse(r => r.url().includes("raven.api.raven_message.send_message_with_attachments") &&
        r.request().method() === "POST");
    await editor.press("Enter");
    const result = await sent;
    assert.equal(result.status(), 200);
    return (await result.json()).message.at(-1).name;
}

async function run() {
    fs.mkdirSync(out, {recursive:true});
    const qa = fixtureProcess(bench, "ru", { DINEXT_RAVEN_DMS: "1", DINEXT_RAVEN_CORPORATE: "1" });
    const sessions = [];
    let neighbor;
    let browser;
    try {
        const fixture = await qa.request({command:"fixture"});
        assert(fixture.corporate && fixture.code);
        const channel = "/raven/" + [fixture.workspace, fixture.channel].map(encodeURIComponent).join("/");
        browser = await chromium.launch({executablePath:process.env.DINEXT_CHROME, args:["--disable-dev-shm-usage"]});
        for (const [index, label] of ["author","reader"].entries()) {
            const account = await qa.request({command:"login", index});
            sessions.push(await observe(browser, account, channel, label));
            console.log("ready", label);
        }
        // A second tab for the same reader must not display the shared channel's status in a DM.
        neighbor = await sessions[1].context.newPage();
        await neighbor.goto(base + "/raven/dm-channel/" + encodeURIComponent(fixture.dms[1]));
        await neighbor.locator(input).first().waitFor();
        await neighbor.evaluate(() => {
            window.crossRoomStatus = false;
            new MutationObserver(() => {
                if (document.querySelector("form .text-shimmer")) window.crossRoomStatus = true;
            }).observe(document.body, {subtree:true, childList:true});
        });
        await sessions[1].page.bringToFront();
        // Both views must be open before the real message is sent. No synthetic socket events.
        const source = await question(sessions[0], fixture);
        const receipt = qa.request({command:"receipt",source});
        receipt.catch(() => {});
        const visible = await Promise.all(sessions.map(async ({page,label}) => {
            const strip = page.locator("form .text-shimmer").first();
            await strip.waitFor({timeout:30000});
            assert.notEqual(await strip.evaluate(el => getComputedStyle(el).animationName), "none");
            const at = Date.now();
            await page.screenshot({path:path.join(out,label+"-busy.png")});
            return at;
        }));
        const done = await receipt;
        assert.equal(done.replyChannel,fixture.channel);
        assert.equal(done.runStatus,"Success");
        assert.notEqual(done.runProvider,"test_provider");
        assert(!done.sharedContent.includes(fixture.code));
        await Promise.all(sessions.map(async ({page,label,phases}) => {
            await page.locator("form .text-shimmer").waitFor({state:"hidden",timeout:20000});
            const answer = page.locator('[data-message-id="' + done.reply + '"] [data-testid="raven-message-card"]').first();
            await answer.getByText(fixture.code,{exact:false}).first().waitFor();
            await answer.scrollIntoViewIfNeeded();
            assert(phases.some(phase=>phase.includes("документ") || phase.includes("Searching documents")));
            assert(phases.every(phase=>!phase.includes(fixture.code) && !phase.includes(fixture.question)));
            assert.equal(phases.at(-1), "");
            assert(!phases.slice(0, -1).includes(""), "The indicator cleared before delivery");
            await page.screenshot({path:path.join(out,label+"-answer.png")});
        }));
        assert.equal(await neighbor.evaluate(() => window.crossRoomStatus), false);
        console.log("Verified",done.runProvider,"DMS answer, both viewers, same channel, indicator cleared");
        fs.writeFileSync(path.join(out,"timing.json"), JSON.stringify(sessions.map((s,i)=>({
            label:s.label, start:s.start, visible:visible[i], end:Date.now(), phases:s.phases,
        }))));
    } finally {
        try {
            for (const {page,context,label} of sessions) {
                const video = page.video();
                await context.close();
                await video.saveAs(path.join(out,label+".webm"));
            }
            await browser?.close();
        } finally {
            await qa.close();
        }
    }
}

run().catch(error=>{ console.error(error); process.exitCode = 1; });
